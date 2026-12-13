import asyncio
import importlib.util
import logging
import os
from contextlib import suppress
from pathlib import Path
from time import monotonic, time

from backend.okx.models import TradingError

log = logging.getLogger("uvicorn.error")


class ModalLogin:
    def __init__(self, store, meter):
        self.store = store
        self.meter = meter
        self.check = None
        self.task = None
        self.url = self.code = self.message = self.deployment_app = ""
        self.state = "idle"

    def view(self):
        config = self.store.state
        local = Path(os.getenv("MODAL_CONFIG_PATH") or Path.home() / ".modal.toml")
        external = bool(os.getenv("MODAL_TOKEN_ID") and os.getenv("MODAL_TOKEN_SECRET")) or local.is_file()
        return dict(installed=importlib.util.find_spec("modal") is not None,
                    logged_in=bool(config.modal_token_id and config.modal_token_secret),
                    external=external, workspace=config.modal_workspace, state=self.state,
                    running=bool(self.task and not self.task.done()), auth_url=self.url,
                    code=self.code, message=self.message, deployment_app=self.deployment_app, check=self.check)

    async def start(self, name=None):
        if not self.view()["installed"]:
            raise TradingError("当前环境没有 Modal SDK，请更新容器或使用 uv run --extra modal 启动", 400)
        await self.cancel()
        self.state, self.message = "starting", "正在获取 Modal 授权链接"
        self.task = asyncio.create_task(self._authorize(name or self.store.state.modal_app))
        await asyncio.wait([self.task], timeout=1)
        return self.view()

    async def _authorize(self, name):
        try:
            import modal
            from modal.config import config
            from modal.token_flow import TokenFlow

            async with asyncio.timeout(20) as deadline, modal.Client.anonymous.aio(config["server_url"]) as client:
                flow = TokenFlow(client)
                async with flow.start.aio("okx-console") as (_, self.url, self.code):
                    deadline.reschedule(asyncio.get_running_loop().time() + 300)
                    self.state, self.message = "waiting", "在 Modal 页面确认工作区，完成后将自动保存"
                    while True:
                        result = await flow.finish.aio()
                        if result is not None:
                            break
            async with asyncio.timeout(15):
                await modal.Client.verify.aio(config["server_url"], (result.token_id, result.token_secret))
            state = self.store.state
            state.modal_token_id = result.token_id
            state.modal_token_secret = result.token_secret
            state.modal_workspace = result.workspace_username
            self.store.save()
        except TimeoutError:
            self.state, self.message = "failed", "Modal 授权超时，请检查服务端网络或使用 Token 登录"
            return
        except Exception as exc:
            log.error("Modal authorization failed: %s", type(exc).__name__)
            self.state, self.message = "failed", f"Modal 授权失败（{type(exc).__name__}），请检查网络后重试"
            return
        finally:
            self.url = self.code = ""
        self._prepare_probe(name)
        await self._probe(name)

    async def set_token(self, token_id, token_secret, name=None):
        if not token_id or not token_secret:
            raise TradingError("请同时填写 Modal Token ID 与 Secret", 400)
        await self.cancel()
        try:
            import modal
            from modal.config import config
            async with asyncio.timeout(15):
                await modal.Client.verify.aio(config["server_url"], (token_id, token_secret))
        except TimeoutError:
            raise TradingError("Modal 验证超时，请检查服务器网络", 504) from None
        except Exception as exc:
            raise TradingError(f"Modal 认证失败（{type(exc).__name__}），请检查 Token 和网络", 502) from None
        state = self.store.state
        state.modal_token_id, state.modal_token_secret, state.modal_workspace = token_id, token_secret, ""
        self.store.save()
        return self.start_probe(name or state.modal_app)

    def start_probe(self, name, *, deploy=False):
        status = self.view()
        if status["running"]:
            raise TradingError("正在登录、部署或试算，请等待完成", 409)
        if not status["installed"] or not (status["logged_in"] or status["external"]):
            raise TradingError("请先安装 Modal SDK 并登录工作区", 400)
        self._prepare_probe(name, deploy)
        self.task = asyncio.create_task(self._probe(name, deploy=deploy))
        return self.view()

    def _prepare_probe(self, name, deploy=False):
        self.check = None
        self.deployment_app = name
        self.state = "deploying" if deploy else "testing"
        self.message = f"正在部署 {name}，完成后会自动试算" if deploy else f"正在检查 {name} 并试算压测与回放"

    async def _probe(self, name, *, deploy=False):
        try:
            async with asyncio.timeout(None if deploy else 15):
                result = await asyncio.to_thread(check_modal_app, self.store, name, deploy=deploy)
        except TimeoutError:
            result = dict(ok=False, detail="检查 Modal 应用超时，请检查网络和工作区")
        if result["ok"]:
            self.state, self.message = "testing", f"正在调用 {name} 的压测与回放函数"
            result = await probe_compute(name, self.meter)
        self.check = result
        self.state = ("deployed" if deploy else "completed") if result["ok"] else "check_failed"
        self.message = result["detail"]
        return result

    async def cancel(self, *, shutdown=False):
        if self.task and not self.task.done():
            if self.state == "deploying" and not shutdown:
                raise TradingError("云端应用正在部署，请等待完成", 409)
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        self.task = self.check = None
        self.state, self.message, self.deployment_app = "idle", "", ""
        return self.view()

    async def disconnect(self):
        await self.cancel()
        state = self.store.state
        state.modal_token_id = state.modal_token_secret = state.modal_workspace = ""
        state.modal_enabled = False
        self.store.save()
        return self.view()


def check_modal_app(store, name, *, deploy=False):
    from backend.plan_simulator import modal_client

    stage = "检查应用"
    try:
        import modal
        from modal.config import config
        from modal.exception import AuthError, NotFoundError, PermissionDeniedError
    except ImportError:
        return dict(ok=False, detail="请更新容器或使用 uv run --extra modal 启动后端")

    try:
        with modal_client(store.modal_credentials()) as client:
            try:
                modal.App.lookup(name, client=client)
            except NotFoundError:
                if not deploy:
                    environment = config.get("environment") or "工作区默认环境"
                    return dict(ok=False, reason="app_not_found", environment=environment,
                                detail=f"环境「{environment}」中找不到应用 {name}。请核对工作区、环境和应用名，首次使用可直接部署。")
                stage = "部署应用"
                from intel.modal_app import compute_app
                compute_app.deploy(name=name, client=client)

            stage = "检查函数"
            missing = []
            for function in ("simulate_trade_plan_batch", "replay_trade_plan_history"):
                try:
                    modal.Function.from_name(name, function, client=client).hydrate()
                except NotFoundError:
                    missing.append(function)
            if missing:
                return dict(ok=False, reason="missing_functions", missing=missing,
                            detail=f"已找到 {name}，缺少函数 {'、'.join(missing)}。请更新原应用，或换一个未使用的应用名部署。")
    except AuthError:
        return dict(ok=False, detail="Modal 凭证不可用，请重新登录")
    except PermissionDeniedError:
        return dict(ok=False, detail=f"当前凭证没有权限{stage}，请核对 Modal 工作区权限")
    except Exception as exc:
        return dict(ok=False, detail=f"Modal {stage}失败（{type(exc).__name__}），请检查服务端网络和 Modal 控制台")
    return dict(ok=True)


async def probe_compute(name, meter):
    from backend.plan_simulator import cloud_batch

    if not meter.available():
        return dict(ok=False, reason="budget", detail="已找到两个函数。Modal 月度估算预算已用完，未进行试算。")
    common = dict(instrument="SOL-USDT-SWAP", direction="long", strategy_type="trend_pullback",
                  as_of=time(), holding_hours=1)
    stress = dict(common, price="100", entries=[dict(price="100", weight="1")], leverage=1,
                  hard_stop_loss="95", tp1="110", tp2="120", atr_pct_4h="2", returns_4h=["-.01", ".01"],
                  funding_rate_pct="0", funding_interval_hours=8,
                  rules=dict(tick=".01", lot=".1", minimum_size=".1", ct_val="1", ct_val_ccy="SOL"))
    replay = dict(common, regime="TREND_BULL", sl_pct="5", tp1_pct="10", tp2_pct="20")
    started = monotonic()
    (reports, stress_error), (history, replay_error) = await asyncio.gather(
        cloud_batch(name, [stress], replaying=False, meter=meter, probe=True),
        cloud_batch(name, [replay], replaying=True, meter=meter, probe=True),
    )
    paths = reports[0].get("paths") if reports else None
    if not stress_error and paths != 4000:
        stress_error = "云端压测未返回 4,000 条路径，请检查部署版本"
    missing = bool(history and history[0].get("history_missing"))
    samples = history[0].get("sample_size") if history else None
    if not replay_error and not missing and not isinstance(samples, int):
        replay_error = "云端回放未返回样本数，请检查部署版本"
    elapsed = round(monotonic() - started, 2)
    stress_status = stress_error or "云端压测通过（4,000 条路径）"
    replay_status = replay_error or ("回放函数已连通，云端暂无历史行情，交易时使用本地回放" if missing
                                     else f"云端回放通过（{samples} 个样本）")
    return dict(ok=not (stress_error or replay_error), history_missing=missing, paths=paths,
                sample_size=samples, elapsed_seconds=elapsed,
                detail=f"{name} 试算用时 {elapsed} 秒 · {stress_status} · {replay_status}")
