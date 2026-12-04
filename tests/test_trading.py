from decimal import Decimal

from backend.okx.models import TradingError


def place(client, size="0.01", price=None, side="buy"):
    return client.post("/api/orders", json={"side": side, "size": size, "price": price})


def mark(client, price):
    return client.post("/api/account/paper-mark", json={"price": price})


def test_paper_market_limit_cancel_and_positions(trader):
    buy = place(trader)
    assert buy.status_code == 201
    assert buy.json()["state"] == "filled"
    assert buy.json()["average_price"] == "100000"
    account = trader.get("/api/account").json()
    assert account["mode"] == "paper"
    assert Decimal(account["cash_usdt"]) == Decimal("18999.5")
    assert Decimal(account["net_equity_usdt"]) == Decimal("19999.5")
    assert account["positions"][0]["size"] == "0.01"
    limit = place(trader, price="98000").json()
    assert limit["state"] == "open"
    assert trader.get("/api/orders").json()[0]["id"] == limit["id"]
    assert trader.delete(f"/api/orders/{limit['id']}").status_code == 204
    assert trader.get("/api/orders").json() == []
    assert trader.delete("/api/orders/missing").status_code == 404
    sell = place(trader, side="sell")
    assert sell.json()["state"] == "filled"
    assert trader.get("/api/account").json()["positions"] == []
    assert place(trader, side="sell").status_code == 409
    fills = trader.app.state.trading.exchange.fills
    assert [(fill.side, fill.fee_usdt) for fill in fills] == [
        ("buy", Decimal("0.5")), ("sell", Decimal("0.5")),
    ]


def test_total_exposure_counts_open_orders_and_holdings(trader):
    assert trader.patch("/api/risk", json={"max_total_exposure_usdt": "2500"}).status_code == 200
    assert place(trader, size="0.03").status_code == 409
    assert place(trader).status_code == 201
    assert place(trader, price="99000").status_code == 201
    rejected = place(trader, price="98000")
    assert rejected.status_code == 409 and "敞口" in rejected.json()["detail"]
    assert trader.patch("/api/risk", json={"max_total_exposure_usdt": "1500"}).status_code == 200
    assert not trader.get("/api/orders").json()
    assert place(trader, side="sell").status_code == 201


def test_daily_loss_halts_stops_and_cancels(trader):
    assert trader.patch("/api/risk", json={"max_daily_loss_usdt": "100"}).status_code == 200
    assert place(trader, size="0.02").status_code == 201
    assert trader.post("/api/strategies/fixed/start").status_code == 200
    assert len(trader.get("/api/orders").json()) == 3
    assert mark(trader, "90000").status_code == 200
    risk = trader.get("/api/risk").json()
    assert risk["daily_halt"] and Decimal(risk["daily_pnl_usdt"]) == Decimal("-201")
    assert trader.get("/api/orders").json() == []
    assert not any(strategy["running"] for strategy in trader.get("/api/strategies").json())
    assert "日亏损" in place(trader).json()["detail"]
    assert trader.patch("/api/risk", json={"kill_switch": False, "max_daily_loss_usdt": "900"}).status_code == 200
    assert place(trader).status_code == 409


def test_grid_places_next_leg_and_stop_only_cancels_its_orders(trader):
    manual = place(trader, price="95500").json()
    base = "/api/strategies/fixed"
    assert trader.patch(base, json={"levels": 1, "order_size": "0.01", "spacing_bps": 100}).status_code == 200
    assert trader.post(f"{base}/start").json()["active_orders"] == 1
    assert trader.patch(base, json={"levels": 2}).status_code == 409
    assert any(Decimal(order["price"]) == 99000 for order in trader.get("/api/orders").json())
    assert mark(trader, "98900").status_code == 200
    orders = trader.get("/api/orders").json()
    assert any(order["side"] == "sell" and Decimal(order["price"]) == 99990 for order in orders)
    assert mark(trader, "100000").status_code == 200
    assert trader.get("/api/account").json()["positions"] == []
    assert len(trader.app.state.trading.exchange.fills) == 2
    assert not trader.post(f"{base}/stop").json()["running"]
    assert [order["id"] for order in trader.get("/api/orders").json()] == [manual["id"]]


def test_adaptive_reprices_after_a_large_move(trader):
    assert trader.patch("/api/strategies/adaptive", json={"levels": 1}).status_code == 200
    assert trader.post("/api/strategies/adaptive/start").status_code == 200
    original, = trader.get("/api/orders").json()
    assert mark(trader, "104000").status_code == 200
    replacement, = trader.get("/api/orders").json()
    assert replacement["id"] != original["id"]
    adaptive = next(item for item in trader.get("/api/strategies").json() if item["id"] == "adaptive")
    assert Decimal(adaptive["active_spacing_bps"]) == 500
    assert not trader.post("/api/strategies/adaptive/stop").json()["running"]
    assert trader.get("/api/orders").json() == []


def test_emergency_stop_clears_manual_and_strategy_orders(trader):
    assert place(trader, price="96000").status_code == 201
    strategy = trader.post("/api/strategies/adaptive/start").json()
    assert strategy["running"] and strategy["active_orders"] == 3
    response = trader.post("/api/risk/emergency-stop")
    assert response.json() == {"cancelled": 4, "kill_switch": True}
    assert not trader.get("/api/orders").json()
    assert not any(strategy["running"] for strategy in trader.get("/api/strategies").json())
    assert place(trader).status_code == 409
    assert trader.post("/api/strategies/fixed/start").status_code == 409
    assert trader.patch("/api/risk", json={"kill_switch": False}).json()["kill_switch"] is False
    assert place(trader, price="96000").status_code == 201
    assert trader.patch("/api/risk", json={"kill_switch": True}).json()["kill_switch"] is True
    assert not trader.get("/api/orders").json()


def test_failed_cancel_all_keeps_trading_halted(trader, monkeypatch):
    exchange = trader.app.state.trading.exchange
    cancel_all = exchange.cancel_all

    async def unavailable():
        raise TradingError("撤单请求暂不可用", 502)

    assert place(trader, price="96000").status_code == 201
    monkeypatch.setattr(exchange, "cancel_all", unavailable)
    assert trader.post("/api/risk/emergency-stop").status_code == 502
    assert trader.get("/api/risk").json()["cancel_pending"]
    assert trader.patch("/api/risk", json={"kill_switch": False}).status_code == 409
    assert place(trader).status_code == 409
    monkeypatch.setattr(exchange, "cancel_all", cancel_all)
    assert trader.post("/api/risk/emergency-stop").json()["cancelled"] == 1
    assert not trader.get("/api/risk").json()["cancel_pending"]
