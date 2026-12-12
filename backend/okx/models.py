from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from intel.universe import valid_swap

ZERO = Decimal(0)
MAKER_FEE = Decimal("0.0002")
TAKER_FEE = Decimal("0.0005")
Money = Annotated[Decimal, Field(gt=0, max_digits=30, decimal_places=16)]
Side = Literal["buy", "sell"]
Direction = Literal["long", "short"]
OrderState = Literal["open", "filled", "canceled"]


class TradingError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class OrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instrument: str
    side: Side
    size: Money
    price: Money | None = None
    tdMode: Literal["isolated"] = "isolated"
    leverage: int = Field(default=1, ge=1, le=3)
    reduce_only: bool = False
    ioc: bool = False
    stop: Money | None = None

    @field_validator("instrument")
    @classmethod
    def swap(cls, value):
        if not valid_swap(value):
            raise ValueError("仅允许 USDT 永续合约")
        return value


@dataclass
class Order:
    id: str
    side: Side
    type: str
    size: Decimal
    price: Decimal | None
    instrument: str
    state: OrderState = "open"
    filled_size: Decimal = ZERO
    average_price: Decimal | None = None
    client_order_id: str | None = None
    reduce_only: bool = False
    leverage: int = 1
    fee_usdt: Decimal = ZERO


@dataclass
class Position:
    instrument: str
    side: Direction
    contracts: Decimal
    base_size: Decimal
    entry_price: Decimal
    mark_price: Decimal
    leverage: int
    margin_usdt: Decimal
    unrealized_pnl_usdt: Decimal = ZERO
    realized_pnl_usdt: Decimal = ZERO
    accumulated_fees_usdt: Decimal = ZERO
    accumulated_funding_usdt: Decimal = ZERO
    liquidation_price: Decimal | None = None
    effective_stop_loss: Decimal | None = None
    breakeven_protected: bool = False
    position_id: str = ""
    taker_fee: Decimal = TAKER_FEE

    @property
    def sign(self):
        return 1 if self.side == "long" else -1

    @property
    def close_side(self) -> Side:
        return "sell" if self.side == "long" else "buy"

    def mark(self, price: Decimal):
        self.mark_price = price
        self.unrealized_pnl_usdt = self.sign * self.base_size * (price - self.entry_price)

    @property
    def costs(self):
        # Positive values are expenses, negative values are credits.
        return self.accumulated_fees_usdt + self.accumulated_funding_usdt

    def breakeven(self, rules):
        raw = (self.entry_price + self.sign * self.costs / self.base_size) / (1 - self.sign * rules.taker_fee)
        return rules.round_price(raw, up=self.side == "long")


@dataclass
class Account:
    cash: Decimal
    equity: Decimal
    positions: dict[str, Position]


@dataclass(frozen=True)
class InstrumentRules:
    tick: Decimal
    lot: Decimal
    minimum_size: Decimal
    ct_val: Decimal
    ct_val_ccy: str
    taker_fee: Decimal = TAKER_FEE

    def round_price(self, price, *, up=False):
        return (price / self.tick).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR) * self.tick

    def contracts(self, base_size):
        return (base_size / (self.ct_val * self.lot)).to_integral_value(rounding=ROUND_FLOOR) * self.lot

    def base(self, contracts):
        return contracts * self.ct_val

    def check(self, request):
        if request.size < self.minimum_size or request.size % self.lot:
            raise TradingError("张数不符合交易规格", 422)
        if any(p and p % self.tick for p in (request.price, request.stop)):
            raise TradingError("价格不符合交易步长", 422)


DEFAULT_RULES = InstrumentRules(Decimal("0.1"), Decimal("0.00000001"), Decimal("0.00001"), Decimal(1), "BTC")


def liquidation(entry, side, leverage):
    sign = 1 if side == "long" else -1
    return entry * (1 - Decimal(sign) / leverage) / (1 - sign * Decimal("0.01"))
