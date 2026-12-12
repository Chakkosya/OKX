import asyncio
import time
from pydantic import TypeAdapter
from collections.abc import Callable
from decimal import Decimal

import httpx

from backend.config import Settings
from backend.integrations.store import IntegrationStore, OkxTarget, TradingMode
from backend.okx.client import OkxRestClient
from backend.okx.models import Account, Position, TradingError
from backend.okx.paper import PaperExchangeAdapter
from backend.risk import RiskManager, RiskPatch
from backend.plan_engine import TradePlanEngine


class TradingService:
    def __init__(
        self,
        settings: Settings,
        *,
        intel_context: Callable[[], dict] | None = None,
        store: IntegrationStore | None = None,
    ):
        self.settings = settings
        self.intel_context = intel_context
        self.store = store if store is not None else IntegrationStore(settings)
        self._okx_client_factory = OkxRestClient.from_credentials
        self.exchange = self._initial_exchange()
        self.risk = RiskManager(settings)
        self.marks: dict[str, Decimal] = {}
        self.account: Account | None = None
        self.lock = asyncio.Lock()
        self.revision = 0
        self.details_revision = 0
        self.cancel_pending = False
        self.active = []
        self.trades = []
        self.generation = 0
        self.raw = {}
        self.last_prices = {}
        self.quote_times = {}
        self.last_error = ""
        self.runtime = None
        self.engine = TradePlanEngine(self)

    def alert(self, message, event="error"):
        if self.runtime:
            self.runtime.alert(message, event)

    def _paper(self, mode):
        return PaperExchangeAdapter(shadow=mode == "shadow", path=self.store.data_dir / f"{mode}.json")

    def _initial_exchange(self):
        mode = self.store.state.active_mode or self.settings.okx_execution_mode
        if mode in ("paper", "shadow"):
            return self._paper(mode)
        if mode == "okx":
            return OkxRestClient(self.settings)
        live = mode == "okx_live"
        creds = self.store.effective_okx_credentials("live" if live else "demo")
        if not creds.configured or (live and self.settings.okx_live_ui_locked):
            raise RuntimeError("已保存的 OKX 通道不可用，请检查密钥与通道权限")
        return self._okx_client_factory(creds.api_key, creds.api_secret, creds.passphrase,
                                        simulated=not live, allow_live=live)

    @property
    def mode(self) -> str:
        if isinstance(self.exchange, PaperExchangeAdapter):
            return "shadow" if self.exchange.shadow else "paper"
        return "okx_demo" if getattr(self.exchange, "simulated", self.settings.okx_simulated) else "okx_live"

    def changed(self, *, quote=False) -> None:
        self.revision += 1
        if not quote:
            self.details_revision = self.revision

    @property
    def trading_blocked(self) -> bool:
        return (self.cancel_pending or self.risk.kill_switch or self.risk.daily_halt or self.risk.profit_halt or self.risk.weekly_halt
                or self.engine.control != "RUNNING" or self.risk.loss_streak >= 3)

    def ensure_can_trade(self) -> None:
        if self.cancel_pending or self.engine.control != "RUNNING":
            raise TradingError("已停止新开仓")
        self.risk.ensure_running()

    async def context(self):
        if not self.settings.ai_context_url:
            raw = self.intel_context() if self.intel_context else {}
        else:
            try:
                async with asyncio.timeout(self.settings.ai_risk_gate_timeout_seconds), httpx.AsyncClient() as http:
                    response = await http.get(self.settings.ai_context_url)
                    response.raise_for_status()
                    raw = response.json()
            except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, OSError, ValueError):
                raw = {}
        if self.runtime and self.runtime.holdings:
            return {**raw, "technical": {**self.runtime.holdings, **raw.get("technical", {})}}
        return raw

    @property
    def live_feed(self):
        return self.mode in ("okx_demo", "okx_live") or (self.mode == "shadow" and self.runtime and
                (self.settings.ai_context_url or self.intel_context == self.runtime.intel.ai_context))

    async def depth(self, symbol, contracts=None, direction=None):
        from intel.orderflow import orderflow
        headers = {"x-simulated-trading": "1"} if self.mode == "okx_demo" else {}
        async with httpx.AsyncClient(headers=headers, timeout=3) as http:
            return await orderflow(http, symbol, contracts, direction)

    async def ai_risk_gate(self) -> dict:
        if not self.store.effective_ai_risk_gate_enabled():
            return {"enabled": False}
        try:
            context = await self.context()
            gate = context.get("risk_gate") if isinstance(context, dict) else None
            if isinstance(gate, dict) and isinstance(gate.get("allow_new_entries"), bool):
                raw_reasons = gate.get("halt_reasons")
                reasons = [reason for reason in raw_reasons if isinstance(reason, str)] if isinstance(raw_reasons, list) else []
                stale = context.get("data_freshness_ok") is False
                no_trade = context.get("action_bias") == "NO_TRADE"
                allowed = gate["allow_new_entries"] and not stale and not no_trade
                if not allowed:
                    if stale and not any("过期" in reason or "新鲜" in reason for reason in reasons):
                        reasons.append("市场情报数据已过期")
                    if not reasons:
                        reasons.append("市场风控暂停新开仓")
                return {"enabled": True, "allow_new_entries": allowed, "halt_reasons": reasons,
                        "suggested_exposure_multiplier": 0.0 if not allowed else gate.get("suggested_exposure_multiplier")}
        except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, OSError, ValueError):
            pass
        return {"enabled": True, "allow_new_entries": False, "suggested_exposure_multiplier": 0.0,
                "halt_reasons": ["市场情报暂不可用"]}

    async def ensure_ai_entries_allowed(self) -> None:
        gate = await self.ai_risk_gate()
        if gate["enabled"] and not gate["allow_new_entries"]:
            reason = "、".join(gate["halt_reasons"]) or "市场风控暂停新开仓"
            raise TradingError(f"情报风控拦截新开仓：{reason}", 409)

    async def reconcile(self, *, quote=False):
        account = await self.exchange.account()
        self.engine.decorate(account)
        self.account = account
        self.risk.observe(account)
        self.marks.update({s: p.mark_price for s, p in account.positions.items()})
        self.changed(quote=quote)
        return account

    async def account_view(self):
        account = self.account or await self.reconcile()
        net_open = sum((p.unrealized_pnl_usdt - p.costs - p.base_size * p.mark_price * p.taker_fee
                        for p in account.positions.values()), Decimal(0))
        return {
            "okx_credentials_configured": any(self.store.effective_okx_credentials(k).configured for k in ("demo", "live")),
            "risk": self.risk.view(), "control": self.engine.control, "warning": self.last_error, "net_open_usdt": str(net_open),
            "feed": "paper" if self.mode == "paper" else "rest" if self.runtime and self.runtime.fallback else "ws" if self.quote_times else "connecting",
            "auto": bool(self.runtime and self.runtime.auto), "voting": self.store.state.voting,
            "wake": self.engine.state.get("wake", {}), "regime": self.raw.get("global_regime"),
            "mode": self.mode, "cash_usdt": str(account.cash), "net_equity_usdt": str(account.equity),
            "ai_configured": self.store.is_ai_configured(), "ai_provider": self.store.state.ai.provider,
            "ai_execution_mode": self.store.state.ai.execution_mode,
            "positions": TypeAdapter(list[Position]).dump_python(list(account.positions.values()), mode="json"),
        }

    async def test_okx_connection(self, target: OkxTarget, draft=None):
        creds = self.store.preview_okx(target, draft or {})
        if not creds.configured:
            raise TradingError("请先填写 OKX API 凭证", 400)
        client = self._okx_client_factory(creds.api_key, creds.api_secret, creds.passphrase,
                                          simulated=target == "demo", allow_live=target == "live")
        start = time.monotonic()
        try:
            await client.check_account_mode()
            account = await client.account()
            result = dict(ok=True, cash_usdt=str(account.cash), detail="连接成功")
        except TradingError as error:
            result = dict(ok=False, cash_usdt=None, detail=str(error))
        finally:
            await client.close()
        return dict(**result, target=target, latency_ms=max(1, int((time.monotonic() - start) * 1000)))

    async def switch_mode(self, mode: TradingMode, *, confirm_phrase="", acknowledge_live_risk=False):
        if mode == self.mode:
            return {"mode": self.mode}
        live = mode == "okx_live"
        if live:
            if self.settings.okx_live_ui_locked:
                raise TradingError("管理员已锁定 Web 端实盘切换", 403)
            if not acknowledge_live_risk or confirm_phrase.strip() != "ENABLE LIVE":
                raise TradingError("切换至 OKX 实盘必须勾选风险确认并输入 ENABLE LIVE", 400)
        if self.active or self.engine.control == "STOP_CLOSING":
            raise TradingError("请等待剧本结束或全平完成")
        if self.cancel_pending or await self.exchange.positions() or await self.exchange.open_orders() or await self.exchange.algos(all_types=True):
            raise TradingError("请先结束所有计划、平仓并撤单后再切换交易通道")
        if mode in ("paper", "shadow"):
            new_exchange = self._paper(mode)
        else:
            creds = self.store.effective_okx_credentials("live" if live else "demo")
            if not creds.configured:
                raise TradingError("请先配置完整的 OKX API 凭证", 400)
            new_exchange = self._okx_client_factory(creds.api_key, creds.api_secret, creds.passphrase,
                                                     simulated=not live, allow_live=live)
        await self.exchange.close()
        self.generation += 1
        self.exchange = new_exchange
        self.marks.clear()
        self.account = None
        self.risk = RiskManager(self.settings)
        self.store.set_active_mode(mode)
        self.engine = TradePlanEngine(self)
        self.raw = {}
        self.last_prices.clear()
        self.quote_times.clear()
        if self.runtime:
            self.runtime.pending.clear()
            self.runtime.holdings.clear()
            self.runtime.scan_requested.set()
        self.last_error = ""
        self.changed()
        return {"mode": self.mode}

    async def update_paper_mark(self, instrument, mark):
        if self.mode != "paper":
            raise TradingError("仅 Paper 支持手动标记价")
        self.marks[instrument] = mark
        await self.exchange.update_mark(instrument, mark)
        self.engine.journal.reversal(instrument, mark)
        await self.cycle()
        return await self.account_view()

    async def halt_and_cancel(self, *, manual=False):
        if manual:
            self.risk.kill_switch = True
        self.cancel_pending = True
        self.generation += 1
        if self.engine.control == "RUNNING":
            self.engine.state["control"] = "PAUSED"
        self.engine.save()
        count = await self.exchange.cancel_all()
        self.cancel_pending = False
        self.engine.save()
        return count

    async def patch_risk(self, patch: RiskPatch):
        if patch.kill_switch is True:
            await self.halt_and_cancel(manual=True)
        if patch.kill_switch is False:
            if self.cancel_pending or self.engine.control in ("STOPPED", "STOP_CLOSING"):
                raise TradingError("请先等待紧急撤单完成")
            if self.risk.kill_switch and self.engine.control == "PAUSED":
                self.engine.resume()
            self.risk.kill_switch = False
        self.risk.update_limits(patch)
        self.generation += 1
        self.engine.save()
        return self.risk.view()

    async def quote(self, symbol, price):
        self.marks[symbol] = price
        self.quote_times[symbol] = time.monotonic()
        if self.engine.control == "STOP_CLOSING" or not self.account:
            return
        self.engine.journal.reversal(symbol, price)
        pos = self.account.positions.get(symbol)
        if isinstance(self.exchange, PaperExchangeAdapter):
            await self.exchange.update_mark(symbol, price)
            if pos:
                await self.reconcile(quote=True)
        elif pos:
            before = pos.unrealized_pnl_usdt
            pos.mark(price)
            self.account.equity += pos.unrealized_pnl_usdt - before
            self.risk.observe(self.account)
            self.changed(quote=True)
        if self.active:
            await self.engine.tick(self.raw, symbol=symbol)

    async def cycle(self):
        if self.engine.control == "STOP_CLOSING":
            await self.engine.drain()
            return
        if self.cancel_pending:
            await self.halt_and_cancel()
        if not self.settings.ai_context_url or not self.raw:
            self.raw = await self.context()
        if self.mode == "paper":
            for s, f in self.raw.get("technical", {}).items():
                if f.get("price"):
                    self.exchange.marks.setdefault(s, Decimal(f["price"]))
            self.marks.update(self.exchange.marks)
        if isinstance(self.exchange, PaperExchangeAdapter):
            for s in self.exchange.book:
                f = self.raw.get("technical", {}).get(s, {})
                if f.get("funding_interval_hours") and f.get("funding_rate_pct") is not None:
                    period = int(Decimal(str(f["funding_interval_hours"])) * 3600)
                    ts = int(time.time()) // period * period
                    self.exchange.settled.setdefault(s, ts)
                    self.exchange.fund(s, Decimal(str(f["funding_rate_pct"])) / 100, ts)
        await self.reconcile()
        await self.engine.tick(self.raw, full=True)
