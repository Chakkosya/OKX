from datetime import datetime, timezone
from decimal import Decimal

from pydantic import BaseModel

from backend.config import Settings
from backend.okx.models import ZERO, Account, Money, Order, OrderRequest, Side, TradingError


class RiskLimits(BaseModel):
    max_order_notional_usdt: Money
    max_total_exposure_usdt: Money
    max_daily_loss_usdt: Money


class RiskPatch(BaseModel):
    kill_switch: bool | None = None
    max_order_notional_usdt: Money | None = None
    max_total_exposure_usdt: Money | None = None
    max_daily_loss_usdt: Money | None = None


class RiskViolation(TradingError):
    pass


def order_notional(side: Side, size: Decimal, price: Decimal | None, mark: Decimal) -> Decimal:
    reference = price or mark
    return size * (max(reference, mark) if side == "sell" else reference)


def remaining_notional(order: Order, mark: Decimal) -> Decimal:
    return order_notional(order.side, order.size - order.filled_size, order.price, mark)


def exposure(account: Account, orders: list[Order]) -> Decimal:
    return account.position * account.mark + sum(
        remaining_notional(order, account.mark)
        for order in orders if order.side == "buy"
    )


class RiskManager:
    def __init__(self, settings: Settings):
        self.limits = RiskLimits(
            max_order_notional_usdt=settings.risk_max_order_notional_usdt,
            max_total_exposure_usdt=settings.risk_max_total_exposure_usdt,
            max_daily_loss_usdt=settings.risk_max_daily_loss_usdt,
        )
        self.kill_switch = False
        self.day = None
        self.opening_equity = ZERO
        self.daily_pnl = ZERO
        self.daily_halt = False

    def observe(self, account: Account) -> None:
        today = datetime.now(timezone.utc).date()
        if today != self.day:
            self.day = today
            self.opening_equity = account.equity
            self.daily_halt = False
        self.daily_pnl = account.equity - self.opening_equity
        if self.daily_pnl <= -self.limits.max_daily_loss_usdt:
            self.daily_halt = True

    def ensure_running(self) -> None:
        if self.kill_switch:
            raise RiskViolation("Kill Switch 已开启")
        if self.daily_halt:
            raise RiskViolation("已触发日亏损熔断")

    def check(self, order: OrderRequest, account: Account, orders: list[Order]) -> None:
        self.ensure_running()
        notional = order_notional(order.side, order.size, order.price, account.mark)
        if notional > self.limits.max_order_notional_usdt:
            raise RiskViolation("超过单笔名义金额上限")
        if order.side == "buy" and exposure(account, orders) + notional > self.limits.max_total_exposure_usdt:
            raise RiskViolation("超过总敞口上限")

    def update_limits(self, changes: RiskPatch) -> None:
        self.limits = self.limits.model_copy(update=changes.model_dump(exclude_none=True, exclude={"kill_switch"}))

    def view(self) -> dict:
        return {
            **self.limits.model_dump(mode="json"),
            "kill_switch": self.kill_switch,
            "daily_pnl_usdt": str(self.daily_pnl),
            "daily_halt": self.daily_halt,
        }
