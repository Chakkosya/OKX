import asyncio
import logging
import uuid
from collections import deque
from collections.abc import Callable
from decimal import Decimal

import httpx

from backend.config import Settings
from backend.okx.client import OkxRestClient
from backend.okx.models import INSTRUMENT, ZERO, Account, Order, OrderRequest, TradingError
from backend.okx.paper import PaperExchangeAdapter
from backend.risk import RiskManager, RiskPatch, RiskViolation, exposure, remaining_notional
from backend.strategy import AdaptiveGridStrategy, FixedGridStrategy, GridPatch, Rung, round_down


class TradingService:
    def __init__(self, settings: Settings, *, intel_context: Callable[[], dict] | None = None):
        self.settings = settings
        self.intel_context = intel_context
        self.exchange = PaperExchangeAdapter() if settings.okx_execution_mode == "paper" else OkxRestClient(settings)
        self.risk = RiskManager(settings)
        self.strategies = {"fixed": FixedGridStrategy(), "adaptive": AdaptiveGridStrategy()}
        self.marks: deque[Decimal] = deque(maxlen=21)
        self.lock = asyncio.Lock()
        self.revision = 0
        self.cancel_pending = False
        self.last_snapshot: tuple | None = None

    @property
    def mode(self) -> str:
        if isinstance(self.exchange, PaperExchangeAdapter):
            return "paper"
        return "okx_demo" if self.settings.okx_simulated else "okx_live"

    def changed(self) -> None:
        self.revision += 1

    @property
    def trading_blocked(self) -> bool:
        return self.cancel_pending or self.risk.kill_switch or self.risk.daily_halt

    def ensure_can_trade(self) -> None:
        if self.cancel_pending:
            raise TradingError("请先等待紧急撤单完成")
        self.risk.ensure_running()

    async def ai_risk_gate(self) -> dict:
        if not self.settings.ai_risk_gate_enabled:
            return {"enabled": False}
        try:
            if self.settings.ai_context_url:
                async with asyncio.timeout(self.settings.ai_risk_gate_timeout_seconds), httpx.AsyncClient() as http:
                    response = await http.get(self.settings.ai_context_url)
                    response.raise_for_status()
                    context = response.json()
            else:
                context = self.intel_context() if self.intel_context is not None else None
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

    async def account_view(self) -> dict:
        account = await self.exchange.account()
        return {
            "mode": self.mode, "okx_credentials_configured": self.settings.okx_credentials_configured,
            "instrument": INSTRUMENT, "cash_usdt": str(account.cash), "net_equity_usdt": str(account.equity),
            "mark_price": str(account.mark), "positions": [
                {"instrument": INSTRUMENT, "size": str(account.position), "notional_usdt": str(account.position * account.mark)}
            ] if account.position else [],
        }

    async def observe(self, account: Account) -> bool:
        previous = self.risk.daily_halt
        self.risk.observe(account)
        if self.risk.daily_halt and not previous:
            await self.halt_and_cancel()
            return True
        return False

    async def portfolio(self) -> tuple[Account, list[Order]]:
        orders = await self.exchange.open_orders()
        account = await self.exchange.account()
        if await self.observe(account):
            orders = []
        return account, orders

    async def place(self, request: OrderRequest) -> Order:
        self.ensure_can_trade()
        if request.side == "buy":
            await self.ensure_ai_entries_allowed()
            self.ensure_can_trade()
        account, orders = await self.portfolio()
        self.ensure_can_trade()
        rules = await self.exchange.rules()
        self.risk.check(request, account, orders)
        if request.size < rules.minimum_size or request.size % rules.lot:
            raise TradingError("数量不符合交易规格", 422)
        if request.price is not None and request.price % rules.tick:
            raise TradingError("限价不符合价格步长", 422)
        try:
            order = await self.exchange.place(request, account.mark)
            if isinstance(self.exchange, PaperExchangeAdapter) and order.state == "filled":
                await self.observe(await self.exchange.account())
            return order
        finally:
            self.changed()

    async def cancel(self, order_id: str) -> None:
        try:
            await self.exchange.cancel(order_id)
        finally:
            self.changed()

    async def halt_and_cancel(self, *, manual: bool = False) -> int:
        if manual:
            self.risk.kill_switch = True
        for strategy in self.strategies.values():
            strategy.running = False
        self.cancel_pending = True
        self.changed()
        count = await self.exchange.cancel_all()
        pending = [rung for strategy in self.strategies.values() for rung in strategy.rungs
                   if rung.client_order_id is not None]
        if pending:
            active = {order.id: order for order in await self.exchange.open_orders()}
            for rung in pending:
                order = await self._tracked_order(rung, active)
                if order is not None and order.state == "open":
                    await self.cancel(order.id)
                    count += 1
                rung.client_order_id = None
        self.cancel_pending = False
        for strategy in self.strategies.values():
            strategy.rungs.clear()
            strategy.message = None
            strategy.active_spacing = None
        return count

    async def patch_risk(self, patch: RiskPatch) -> dict:
        if patch.kill_switch is False and self.cancel_pending:
            raise TradingError("请先确认紧急撤单完成")
        self.risk.update_limits(patch)
        self.changed()
        if patch.kill_switch is True:
            await self.halt_and_cancel(manual=True)
        if patch.kill_switch is False:
            self.risk.kill_switch = False
        try:
            account, orders = await self.portfolio()
            await self.trim_risk(account, orders)
        except TradingError as error:
            raise TradingError("风控限额已更新，但收缩现有挂单失败，请核对挂单或重试", error.status) from None
        return self.risk.view()

    async def trim_risk(self, account: Account, orders: list[Order]) -> bool:
        total = exposure(account, orders)
        changed = False
        for order in orders:
            if order.state != "open":
                continue
            remaining = remaining_notional(order, account.mark)
            overexposed_buy = order.side == "buy" and total > self.risk.limits.max_total_exposure_usdt
            if remaining > self.risk.limits.max_order_notional_usdt or overexposed_buy:
                await self.cancel(order.id)
                changed = True
                if order.side == "buy":
                    total -= remaining
        return changed

    async def update_paper_mark(self, mark: Decimal) -> dict:
        if not isinstance(self.exchange, PaperExchangeAdapter):
            raise TradingError("仅 Paper 模式支持手动标记价")
        self.exchange.mark = mark
        self.changed()
        await self.cycle(match_paper=True)
        return await self.account_view()

    def patch_strategy(self, strategy_id: str, patch: GridPatch) -> dict:
        strategy = self.strategies[strategy_id]
        if strategy.running or strategy.rungs:
            raise TradingError("请先停止策略并等待撤单完成")
        strategy.params = strategy.params.model_copy(update=patch.model_dump(exclude_none=True))
        self.changed()
        return strategy.view()

    async def start(self, strategy_id: str) -> dict:
        strategy = self.strategies[strategy_id]
        self.ensure_can_trade()
        if strategy.running:
            return strategy.view()
        if strategy.rungs:
            raise TradingError("请先等待撤单完成")
        await self.ensure_ai_entries_allowed()
        self.ensure_can_trade()
        account, orders = await self.portfolio()
        self.ensure_can_trade()
        rules = await self.exchange.rules()
        size = strategy.params.order_size
        if size < rules.minimum_size or size % rules.lot:
            raise TradingError("每格数量不符合交易规格", 422)
        self.record_mark(account.mark)
        strategy.reset_grid(account.mark, strategy.spacing(list(self.marks)), rules.tick)
        strategy.running = True
        self.changed()
        try:
            await self.step(strategy, account, orders)
        except TradingError as error:
            await self._stop_after_failure(strategy, error)
            raise
        return strategy.view()

    async def _stop_after_failure(self, strategy: FixedGridStrategy, error: TradingError) -> None:
        try:
            await self.stop(strategy.id)
        except TradingError as cleanup_error:
            strategy.message = f"{error}；撤单待确认：{cleanup_error}"
        else:
            strategy.message = str(error)
        self.changed()

    async def stop(self, strategy_id: str) -> dict:
        strategy = self.strategies[strategy_id]
        strategy.running = False
        self.changed()
        try:
            if strategy.view()["active_orders"]:
                active = {order.id: order for order in await self.exchange.open_orders()}
                failure = None
                for rung in strategy.rungs:
                    try:
                        await self._reconcile_rung(rung, active)
                        if rung.order_id is not None:
                            await self.cancel(rung.order_id)
                            active.pop(rung.order_id, None)
                            rung.order_id = None
                    except TradingError as error:
                        failure = error
                if failure:
                    raise failure
        except TradingError as error:
            strategy.message = str(error)
            raise
        strategy.rungs.clear()
        strategy.active_spacing = None
        strategy.message = None
        return strategy.view()

    def record_mark(self, mark: Decimal) -> None:
        if not self.marks or self.marks[-1] != mark:
            self.marks.append(mark)

    async def _tracked_order(self, rung: Rung, active: dict[str, Order]) -> Order | None:
        if rung.order_id is not None:
            order = active.get(rung.order_id)
            return order if order is not None else await self.exchange.order(rung.order_id)
        if rung.client_order_id is not None:
            for order in active.values():
                if order.client_order_id == rung.client_order_id:
                    return order
            try:
                return await self.exchange.order(client_order_id=rung.client_order_id)
            except TradingError as error:
                if error.status != 404:
                    raise
        return None

    def _settle_rung_order(self, rung: Rung, order: Order) -> None:
        rung.order_id = rung.client_order_id = None
        if order.side == "buy":
            rung.inventory += order.filled_size + order.base_fee
        else:
            rung.inventory = max(ZERO, rung.inventory - order.filled_size + order.base_fee)
        self.changed()

    async def _reconcile_rung(self, rung: Rung, active: dict[str, Order]) -> bool:
        if rung.order_id is None and rung.client_order_id is None:
            return False
        order = await self._tracked_order(rung, active)
        if order is None:
            rung.client_order_id = None
            self.changed()
            return True
        if order.state == "open":
            active[order.id] = order
            if rung.client_order_id is not None:
                rung.order_id = order.id
                rung.client_order_id = None
                self.changed()
            return False
        active.pop(order.id, None)
        self._settle_rung_order(rung, order)
        return True

    async def reconcile(self, strategy: FixedGridStrategy, active: dict[str, Order]) -> bool:
        settled = False
        for rung in strategy.rungs:
            if await self._reconcile_rung(rung, active):
                settled = True
        return settled

    async def step(self, strategy: FixedGridStrategy, account: Account, orders: list[Order]) -> tuple[Account, list[Order]]:
        rules = await self.exchange.rules()
        active = {order.id: order for order in orders}
        if await self.reconcile(strategy, active):
            account, orders = await self.portfolio()
            active = {order.id: order for order in orders}
        if self.trading_blocked or not strategy.running:
            return account, list(active.values())
        spacing = strategy.spacing(list(self.marks))
        if strategy.should_recenter(account.mark, spacing) and all(
            rung.inventory < rules.minimum_size and rung.client_order_id is None and
            (rung.order_id is None or (rung.order_id in active and active[rung.order_id].filled_size == 0))
            for rung in strategy.rungs
        ):
            for rung in strategy.rungs:
                if rung.order_id is not None:
                    await self.cancel(rung.order_id)
                    active.pop(rung.order_id, None)
            if await self.reconcile(strategy, active):
                account, orders = await self.portfolio()
                active = {order.id: order for order in orders}
                if self.trading_blocked or not strategy.running:
                    return account, orders
            if all(rung.inventory < rules.minimum_size and rung.order_id is None and rung.client_order_id is None
                   for rung in strategy.rungs):
                strategy.reset_grid(account.mark, spacing, rules.tick)
                self.changed()
        message = None
        for rung in strategy.rungs:
            if rung.order_id is not None or rung.client_order_id is not None:
                continue
            sell_size = round_down(rung.inventory, rules.lot)
            selling = sell_size >= rules.minimum_size
            price = rung.sell if selling else rung.buy
            if price <= 0 or (not selling and price >= account.mark):
                continue
            request = OrderRequest(
                side="sell" if selling else "buy", size=sell_size if selling else strategy.params.order_size,
                price=price,
            )
            try:
                self.risk.check(request, account, list(active.values()))
            except RiskViolation as error:
                message = str(error)
                continue
            cl_ord_id = uuid.uuid4().hex
            rung.client_order_id = cl_ord_id
            self.changed()
            order = await self.exchange.place(
                request, account.mark, maker_only=not selling or price > account.mark, client_order_id=cl_ord_id,
            )
            if order.state == "open":
                rung.order_id = order.id
                rung.client_order_id = None
                active[order.id] = order
                self.changed()
            else:
                self._settle_rung_order(rung, order)
                account, orders = await self.portfolio()
                active = {order.id: order for order in orders}
                if self.trading_blocked or not strategy.running:
                    return account, orders
        if message != strategy.message:
            strategy.message = message
            self.changed()
        return account, list(active.values())

    async def cycle(self, *, match_paper: bool = False) -> None:
        if self.cancel_pending:
            try:
                await self.halt_and_cancel()
            except TradingError as error:
                logging.getLogger("uvicorn.error").warning("Emergency cancellation: %s", error)
        for strategy in self.strategies.values():
            if not strategy.running and strategy.rungs:
                try:
                    await self.stop(strategy.id)
                except TradingError:
                    pass
        account, orders = await self.portfolio()
        if not self.trading_blocked:
            if await self.trim_risk(account, orders):
                account, orders = await self.portfolio()
            if match_paper and not self.trading_blocked:
                await self.exchange.update_mark(account.mark)
                account, orders = await self.portfolio()
        self.record_mark(account.mark)
        for strategy in self.strategies.values():
            if self.trading_blocked:
                break
            if strategy.running:
                try:
                    account, orders = await self.step(strategy, account, orders)
                except TradingError as error:
                    await self._stop_after_failure(strategy, error)
                    account, orders = await self.portfolio()
        snapshot = (
            account, tuple((order.id, order.filled_size) for order in orders),
            self.risk.day, self.risk.daily_pnl, self.risk.daily_halt, self.cancel_pending,
        )
        if snapshot != self.last_snapshot:
            self.last_snapshot = snapshot
            self.changed()

    async def run(self) -> None:
        while True:
            await asyncio.sleep(2)
            try:
                async with self.lock:
                    await self.cycle()
            except asyncio.CancelledError:
                raise
            except TradingError as error:
                logging.getLogger("uvicorn.error").warning("Trading cycle: %s", error)
            except Exception:
                logging.getLogger("uvicorn.error").exception("Unexpected error in trading cycle")
