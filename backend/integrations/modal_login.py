import asyncio
import importlib.util
import logging
import os
from contextlib import suppress
from pathlib import Path

from backend.okx.models import TradingError

log = logging.getLogger("uvicorn.error")


class ModalLogin:
    def __init__(self, store):
        self.store = store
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
                    code=self.code, message=self.message, deployment_app=self.deployment_app)

    async def start(self):
        if not self.view()["installed"]:
            raise TradingError("当前环境没有 Modal SDK，请更新容器或使用 uv run --extra modal 启动", 400)
        await self.cancel()
        self.state, self.message = "starting", "正在获取 Modal 授权链接"
        self.task = asyncio.create_task(self._authorize())
        await asyncio.wait([self.task], timeout=1)
        return self.view()

    async def _authorize(self):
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
            self.state, self.message = "completed", "Modal 登录成功，凭证已加密保存"
        except TimeoutError:
            self.state, self.message = "failed", "Modal 授权超时，请检查服务端网络或使用 Token 登录"
        except Exception as exc:
            log.error("Modal authorization failed: %s", type(exc).__name__)
            self.state, self.message = "failed", f"Modal 授权失败（{type(exc).__name__}），请检查网络后重试"
        finally:
            self.url = self.code = ""

    async def set_token(self, token_id, token_secret):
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
        self.state, self.message = "completed", "Modal Token 验证通过，已加密保存"
        return self.view()

    def deploy(self, name):
        status = self.view()
        if status["running"]:
            raise TradingError("正在登录或部署 Modal，请等待完成", 409)
        if not status["installed"] or not (status["logged_in"] or status["external"]):
            raise TradingError("请先安装 Modal SDK 并登录工作区", 400)
        self.deployment_app = name
        self.state, self.message = "deploying", f"正在部署 {name} 的压测与回放函数，完成后会自动检查"
        self.task = asyncio.create_task(self._deploy(name))
        return self.view()

    async def _deploy(self, name):
        result = await asyncio.to_thread(check_modal_app, self.store, name, deploy=True)
        self.state = "deployed" if result["ok"] else "deploy_failed"
        self.message = result["detail"]

    async def cancel(self, *, shutdown=False):
        if self.task and not self.task.done():
            if self.state == "deploying" and not shutdown:
                raise TradingError("云端应用正在部署，请等待完成", 409)
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        self.task = None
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
    return dict(ok=True, detail=f"{name} 压测与回放函数可用")
