from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, Field

INSTRUMENT = "BTC-USDT"
ZERO = Decimal("0")
MAKER_FEE = Decimal("0.0002")
TAKER_FEE = Decimal("0.0005")
Money = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=8)]
Side = Literal["buy", "sell"]
OrderType = Literal["limit", "market", "post_only"]
OrderState = Literal["open", "filled", "canceled"]


class TradingError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class OrderRequest(BaseModel):
    instrument: Literal["BTC-USDT"] = INSTRUMENT
    side: Side
    size: Money
    price: Money | None = None


@dataclass
class Order:
    id: str
    side: Side
    type: OrderType
    size: Decimal
    price: Decimal | None
    state: OrderState = "open"
    filled_size: Decimal = ZERO
    average_price: Decimal | None = None
    instrument: str = INSTRUMENT
    base_fee: Decimal = ZERO
    client_order_id: str | None = None


@dataclass(frozen=True)
class Fill:
    order_id: str
    side: Side
    size: Decimal
    price: Decimal
    fee_usdt: Decimal


@dataclass(frozen=True)
class Account:
    cash: Decimal
    position: Decimal
    mark: Decimal

    @property
    def equity(self) -> Decimal:
        return self.cash + self.position * self.mark


@dataclass(frozen=True)
class InstrumentRules:
    tick: Decimal
    lot: Decimal
    minimum_size: Decimal


DEFAULT_RULES = InstrumentRules(Decimal("0.1"), Decimal("0.00000001"), Decimal("0.00001"))


class Exchange(Protocol):
    async def account(self) -> Account: ...
    async def rules(self) -> InstrumentRules: ...
    async def open_orders(self) -> list[Order]: ...
    async def order(self, order_id: str | None = None, *, client_order_id: str | None = None) -> Order: ...
    async def place(
        self, request: OrderRequest, mark: Decimal, *, maker_only: bool = False, client_order_id: str | None = None,
    ) -> Order: ...
    async def cancel(self, order_id: str) -> None: ...
    async def cancel_all(self) -> int: ...
    async def close(self) -> None: ...
