from decimal import Decimal

from .models import (
    DEFAULT_RULES, MAKER_FEE, TAKER_FEE, ZERO, Account, Fill, InstrumentRules, Order, OrderRequest, TradingError,
)


class PaperExchangeAdapter:
    def __init__(self, cash: Decimal = Decimal("20000"), mark: Decimal = Decimal("100000")):
        self.cash = cash
        self.mark = mark
        self.position = ZERO
        self.orders: dict[str, Order] = {}
        self.fills: list[Fill] = []

    async def account(self) -> Account:
        return Account(self.cash, self.position, self.mark)

    async def rules(self) -> InstrumentRules:
        return DEFAULT_RULES

    async def open_orders(self) -> list[Order]:
        return [order for order in self.orders.values() if order.state == "open"]

    async def order(self, order_id: str | None = None, *, client_order_id: str | None = None) -> Order:
        if bool(order_id) == bool(client_order_id):
            raise ValueError("Specify exactly one order ID")
        if order_id:
            order = self.orders.get(order_id)
        else:
            order = next((order for order in self.orders.values() if order.client_order_id == client_order_id), None)
        if order is None:
            raise TradingError("订单不存在", 404)
        return order

    async def place(
        self, request: OrderRequest, mark: Decimal, *, maker_only: bool = False, client_order_id: str | None = None,
    ) -> Order:
        price = request.price
        crosses = price is None or (mark <= price if request.side == "buy" else mark >= price)
        if crosses and maker_only:
            raise TradingError("Post-only 订单会立即成交")
        active = await self.open_orders()
        if request.side == "buy":
            reserved = sum(order.price * order.size * (1 + MAKER_FEE) for order in active if order.side == "buy")
            cost = request.size * (mark if crosses else price) * (1 + (TAKER_FEE if crosses else MAKER_FEE))
            if reserved + cost > self.cash:
                raise TradingError("USDT 可用余额不足")
        else:
            reserved = sum(order.size for order in active if order.side == "sell")
            if reserved + request.size > self.position:
                raise TradingError("BTC 可用余额不足")
        order = Order(
            str(len(self.orders) + 1), request.side,
            "market" if price is None else "post_only" if maker_only else "limit",
            request.size, price, client_order_id=client_order_id,
        )
        self.orders[order.id] = order
        if crosses:
            self.fill(order, mark, TAKER_FEE)
        return order

    def fill(self, order: Order, price: Decimal, rate: Decimal) -> None:
        notional = order.size * price
        fee = notional * rate
        if order.side == "buy":
            self.cash -= notional + fee
            self.position += order.size
        else:
            self.cash += notional - fee
            self.position -= order.size
        order.state = "filled"
        order.filled_size = order.size
        order.average_price = price
        self.fills.append(Fill(order.id, order.side, order.size, price, fee))

    async def update_mark(self, mark: Decimal) -> None:
        self.mark = mark
        for order in await self.open_orders():
            if (order.side == "buy" and mark <= order.price) or (order.side == "sell" and mark >= order.price):
                self.fill(order, order.price, MAKER_FEE)

    async def cancel(self, order_id: str) -> None:
        order = await self.order(order_id)
        if order.state != "open":
            raise TradingError("订单已结束")
        order.state = "canceled"

    async def cancel_all(self) -> int:
        active = await self.open_orders()
        for order in active:
            order.state = "canceled"
        return len(active)

    async def close(self) -> None:
        pass
