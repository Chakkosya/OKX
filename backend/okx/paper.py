import json
from dataclasses import asdict
from decimal import Decimal
from uuid import uuid4

import httpx
from pydantic import TypeAdapter

from .client import parse_rules
from .models import (MAKER_FEE, TAKER_FEE, ZERO, Account, InstrumentRules, Order, OrderRequest,
                     Position, TradingError, liquidation)


class PaperExchangeAdapter:
    def __init__(self, cash=Decimal("20000"), *, shadow=False, path=None):
        self.shadow = shadow
        self.path = path
        state = json.loads(path.read_text("utf-8")) if path and path.exists() else {}
        self.wallet = Decimal(state.get("wallet", cash))
        self.marks = {s: Decimal(v) for s, v in state.get("marks", {}).items()}
        self.book = TypeAdapter(dict[str, Position]).validate_python(state.get("book", {}))
        self.orders = TypeAdapter(dict[str, Order]).validate_python(state.get("orders", {}))
        self.instrument_rules = TypeAdapter(dict[str, InstrumentRules]).validate_python(state.get("rules", {}))
        self.stops = state.get("stops", {})
        self.settled = state.get("settled", {})
        self.closed = state.get("closed", {})
        self.allowed: set[str] = set()

    def save(self):
        if self.path:
            from backend.integrations.store import atomic_write_json
            atomic_write_json(self.path, {
                "wallet": self.wallet, "marks": self.marks, "stops": self.stops, "closed": self.closed,
                "settled": self.settled, "book": {s: asdict(p) for s, p in self.book.items()},
                "orders": {k: asdict(o) for k, o in self.orders.items()},
                "rules": {s: asdict(r) for s, r in self.instrument_rules.items() if s in self.marks}})

    async def account(self):
        locked = sum((p.margin_usdt for p in self.book.values()), ZERO)
        reserved = sum((self.instrument_rules[o.instrument].base(o.size) * o.price *
                        (Decimal(1) / o.leverage + TAKER_FEE)
                        for o in await self.open_orders() if not o.reduce_only), ZERO)
        equity = self.wallet + sum((p.unrealized_pnl_usdt for p in self.book.values()), ZERO)
        return Account(self.wallet - locked - reserved, equity, dict(self.book))

    async def positions(self):
        return dict(self.book)

    async def rules(self, instrument):
        if instrument not in self.instrument_rules:
            try:
                async with httpx.AsyncClient(timeout=5) as http:
                    result = await http.get("https://www.okx.com/api/v5/public/instruments", params={"instType": "SWAP"})
                    result.raise_for_status()
                    self.instrument_rules.update(parse_rules(result.json()["data"]))
            except (httpx.HTTPError, ValueError, KeyError):
                raise TradingError("无法获取公开合约规格", 502) from None
        if instrument not in self.instrument_rules:
            raise TradingError("缺少合约规格", 404)
        return self.instrument_rules[instrument]

    async def open_orders(self):
        return [o for o in self.orders.values() if o.state == "open"]

    async def order(self, instrument, order_id=None, *, client_order_id=None):
        for o in self.orders.values():
            if o.instrument == instrument and (o.id == order_id or client_order_id and o.client_order_id == client_order_id):
                return o
        raise TradingError("订单不存在", 404)

    async def set_leverage(self, instrument, leverage):
        if instrument not in self.allowed or leverage not in (1, 2, 3):
            raise TradingError("不在合格池或杠杆超限")

    async def place(self, request: OrderRequest, mark=None, *, client_order_id=None):
        symbol = request.instrument
        if client_order_id and client_order_id in self.orders:
            return self.orders[client_order_id]
        if not request.reduce_only and symbol not in self.allowed:
            raise TradingError("不在情报合格池")
        spec = await self.rules(symbol)
        spec.check(request)
        mark = mark or self.marks.get(symbol)
        if not mark:
            raise TradingError("等待标记价")
        self.marks[symbol] = mark
        pos = self.book.get(symbol)
        price = request.price
        crosses = price is None or (mark <= price if request.side == "buy" else mark >= price)
        if request.reduce_only:
            if not pos or request.side != pos.close_side or request.size > pos.contracts:
                raise TradingError("只减仓订单不能反向开仓")
        else:
            if pos and (pos.close_side == request.side or pos.leverage != request.leverage):
                raise TradingError("同币种仓位冲突")
            cost = spec.base(request.size) * (mark if crosses else price) * (Decimal(1) / request.leverage + TAKER_FEE)
            if cost > (await self.account()).cash:
                raise TradingError("USDT 可用保证金不足")
        cid = client_order_id or uuid4().hex
        order = Order(cid, request.side, "limit" if price else "market", request.size, price, symbol,
                      client_order_id=cid, reduce_only=request.reduce_only, leverage=request.leverage)
        self.orders[cid] = order
        if crosses:
            self.fill(order, mark, TAKER_FEE)
        elif request.ioc:
            order.state = "canceled"
        self.save()
        return order

    def fill(self, order, price, rate, *, liquidated=False):
        symbol = order.instrument
        qty = self.instrument_rules[symbol].base(order.size)
        fee = qty * price * rate
        pos = self.book.get(symbol)
        if order.reduce_only:
            if not pos or order.side != pos.close_side or order.size > pos.contracts:
                order.state = "canceled"
                return
            pnl = pos.sign * (price - pos.entry_price) * qty
            if liquidated:
                pnl = max(pnl, -pos.margin_usdt + fee)
            pos.realized_pnl_usdt += pnl
            self.wallet += pnl
            pos.margin_usdt -= pos.margin_usdt * order.size / pos.contracts
            pos.contracts -= order.size
            pos.base_size -= qty
        else:
            if pos and pos.close_side == order.side:
                order.state = "canceled"
                return
            if not pos:
                pos = Position(symbol, "long" if order.side == "buy" else "short", ZERO, ZERO,
                               price, price, order.leverage, ZERO, position_id=order.id)
                self.book[symbol] = pos
            pos.entry_price = (pos.entry_price * pos.base_size + qty * price) / (pos.base_size + qty)
            pos.contracts += order.size
            pos.base_size += qty
            pos.margin_usdt += qty * price / order.leverage
            pos.liquidation_price = liquidation(pos.entry_price, pos.side, pos.leverage)
        pos.mark(self.marks[symbol])
        pos.accumulated_fees_usdt += fee
        self.wallet -= fee
        order.state, order.filled_size, order.average_price, order.fee_usdt = "filled", order.size, price, fee
        if not pos.contracts:
            self.closed[pos.position_id] = {"net_pnl_usdt": str(pos.realized_pnl_usdt - pos.costs),
                "fees_usdt": str(pos.accumulated_fees_usdt), "funding_usdt": str(pos.accumulated_funding_usdt),
                "exit_price": str(price), "liquidated": liquidated}
            del self.book[symbol]
            self.settled.pop(symbol, None)

    def fund(self, symbol, rate, timestamp):
        if symbol in self.book and timestamp > self.settled.get(symbol, 0):
            pos = self.book[symbol]
            cost = pos.sign * pos.base_size * pos.mark_price * rate
            pos.accumulated_funding_usdt += cost
            self.wallet -= cost
            self.settled[symbol] = timestamp
            self.save()

    async def update_mark(self, instrument, mark, *, match=True):
        self.marks[instrument] = mark
        pos = self.book.get(instrument)
        if pos:
            pos.mark(mark)
            if pos.sign * (mark - pos.liquidation_price) <= 0:
                order = Order(uuid4().hex, pos.close_side, "market", pos.contracts, None, instrument, reduce_only=True)
                self.fill(order, mark, TAKER_FEE, liquidated=True)
                for o in await self.open_orders():
                    if o.instrument == instrument:
                        o.state = "canceled"
                self.save()
                return
        if match:
            for order in await self.open_orders():
                if order.instrument == instrument and (mark <= order.price if order.side == "buy" else mark >= order.price):
                    self.fill(order, order.price, MAKER_FEE)
                    self.save()

    async def reduce(self, pos, size, cid):
        return await self.place(OrderRequest(instrument=pos.instrument, side=pos.close_side, size=size,
                                             reduce_only=True), client_order_id=cid)

    async def stop_filled(self, symbol, algo_id):
        return False

    async def settlement(self, symbol, position_id, opened):
        return self.closed.get(position_id)

    async def algos(self, *, all_types=False):
        return list(self.stops.values())

    async def stop(self, pos, price, cid):
        self.stops[cid] = {"instId": pos.instrument, "algoId": cid, "algoClOrdId": cid,
                           "slTriggerPx": str(price), "sz": str(pos.contracts), "side": pos.close_side}
        self.save()
        return cid

    async def cancel_algos(self, rows):
        for row in rows:
            self.stops.pop(row["algoId"], None)
        self.save()

    async def cancel(self, instrument, order_id):
        order = await self.order(instrument, order_id)
        if order.state == "open":
            order.state = "canceled"
            self.save()

    async def cancel_all(self):
        active = await self.open_orders()
        for order in active:
            order.state = "canceled"
        self.save()
        return len(active)

    async def close(self):
        self.save()
