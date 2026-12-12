import asyncio
from decimal import Decimal as D

import pytest
from pydantic import ValidationError

from backend.okx.models import InstrumentRules, OrderRequest, TradingError
from backend.okx.paper import PaperExchangeAdapter

ETH = "ETH-USDT-SWAP"
SOL = "SOL-USDT-SWAP"


def setup(exchange):
    exchange.allowed.update([ETH, SOL])
    for symbol, value in ((ETH, ".1"), (SOL, "1")):
        exchange.instrument_rules[symbol] = InstrumentRules(D(".01"), D(1), D(1), D(value), symbol.split("-")[0])


def test_isolated_long_short_funding_and_liquidation(tmp_path):
    async def exercise():
        path = tmp_path / "paper.json"
        ex = PaperExchangeAdapter(path=path)
        setup(ex)
        for symbol, side, mark in [(ETH, "buy", "2000"), (SOL, "sell", "100")]:
            await ex.place(OrderRequest(instrument=symbol, side=side, size=2, leverage=2), D(mark))
        assert (await ex.account()).cash == D("19699.70")
        await ex.update_mark(SOL, D(90))
        ex.fund(SOL, D(".001"), 1)
        ex.fund(SOL, D(".001"), 1)
        assert (await ex.account()).equity == D("20019.88")
        await ex.update_mark(ETH, D(500))
        assert set(ex.book) == {SOL}
        ex = PaperExchangeAdapter(path=path)
        assert ex.book[SOL].accumulated_funding_usdt == D("-.18")
        with pytest.raises(TradingError):
            await ex.reduce(ex.book[SOL], D(3), "oversell")
        await ex.reduce(ex.book[SOL], D(2), "exit")
        assert not ex.book and (await ex.account()).equity == D("19819.79")
    asyncio.run(exercise())


def test_limit_reservation_and_partial_reduce():
    async def exercise():
        ex = PaperExchangeAdapter(cash=D(300))
        setup(ex)
        req = OrderRequest(instrument=SOL, side="buy", size=2, price=99)
        order = await ex.place(req, D(100), client_order_id="abc")
        assert order == await ex.place(req, D(100), client_order_id="abc")
        with pytest.raises(TradingError, match="保证金"):
            await ex.place(req, D(100))
        await ex.cancel(SOL, order.id)
        await ex.place(req, D(100))
        await ex.update_mark(SOL, D(98))
        await ex.reduce(ex.book[SOL], D(1), "reduce")
        assert ex.book[SOL].contracts == 1 and ex.book[SOL].realized_pnl_usdt == -1
    asyncio.run(exercise())


def test_only_swap_isolated_and_whitelist():
    for symbol in ["BTC-USDT", "USDC-USDT-SWAP", "BTC3L-USDT-SWAP"]:
        with pytest.raises(ValidationError):
            OrderRequest(instrument=symbol, side="buy", size=1)
    with pytest.raises(ValidationError):
        OrderRequest(instrument=ETH, tdMode="cross", side="sell", size=1)
    with pytest.raises(TradingError, match="合格池"):
        asyncio.run(PaperExchangeAdapter().place(OrderRequest(instrument=SOL, side="sell", size=1)))


def test_shadow_has_local_fills_only(trader):
    trader.app.state.trading.intel_context = lambda: {}
    assert trader.post("/api/integrations/okx/mode", json={"mode": "shadow"}).status_code == 200
    ex = trader.app.state.trading.exchange
    assert isinstance(ex, PaperExchangeAdapter) and ex.shadow
    setup(ex)
    asyncio.run(ex.place(OrderRequest(instrument=SOL, side="sell", size=1), D(100)))
    assert trader.post("/api/account/paper-mark", json={"instrument": SOL, "price": "99"}).status_code == 409
    assert trader.post("/api/integrations/okx/mode", json={"mode": "paper"}).status_code == 409


def test_failed_cancel_all_keeps_trading_halted(trader, monkeypatch):
    exchange = trader.app.state.trading.exchange
    setup(exchange)
    asyncio.run(exchange.place(OrderRequest(instrument=ETH, side="buy", size=1, price=100), D(101)))
    cancel_all = exchange.cancel_all

    async def unavailable():
        raise TradingError("撤单请求暂不可用", 502)

    monkeypatch.setattr(exchange, "cancel_all", unavailable)
    assert trader.post("/api/risk/emergency-stop").status_code == 502
    assert trader.get("/api/risk").json()["cancel_pending"]
    assert trader.patch("/api/risk", json={"kill_switch": False}).status_code == 409
    monkeypatch.setattr(exchange, "cancel_all", cancel_all)
    assert trader.post("/api/risk/emergency-stop").json()["cancelled"] == 1
    assert not trader.get("/api/risk").json()["cancel_pending"]
