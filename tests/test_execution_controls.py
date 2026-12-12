import asyncio
from decimal import Decimal as D

from backend.okx.models import OrderRequest, TradingError
from backend.risk import RiskManager
from plan_cases import SOL, ETH, intel, plan
from test_plan_engine import arm, quote
from test_plan_risk import preview


def test_close_keeps_protection_until_confirmed(trader, monkeypatch):
    t = trader.app.state.trading
    arm(t, intel())
    quote(trader, SOL, 100)
    stops = list(t.exchange.stops)
    original = t.exchange.reduce

    async def fail(*args):
        raise TradingError("offline")

    monkeypatch.setattr(t.exchange, "reduce", fail)
    assert trader.post("/api/control/stop-and-close").json()["control"] == "STOP_CLOSING"
    assert list(t.exchange.stops) == stops and stops
    monkeypatch.setattr(t.exchange, "reduce", original)
    asyncio.run(t.cycle())
    assert not t.exchange.stops and t.engine.control == "STOPPED"


def test_tp1_remainder_and_single_exit(trader, monkeypatch):
    t = trader.app.state.trading
    raw = intel()
    p = arm(t, raw)
    arm(t, raw, ETH)
    quote(trader, ETH, 100)
    quote(trader, SOL, 100)
    original = t.exchange.reduce
    sizes = []

    async def partial(pos, qty, cid):
        sizes.append(qty)
        return await original(pos, D(1) if len(sizes) == 1 else qty, cid)

    monkeypatch.setattr(t.exchange, "reduce", partial)
    quote(trader, SOL, 110)
    assert p["status"] == "ACTIVE" and D(p["tp1_filled"]) == 1
    quote(trader, SOL, 110)
    assert sizes[1] == sizes[0] - 1 and p["status"] == "PARTIAL_TP"
    assert D(p["budget_preview"]["contracts"]) == t.exchange.book[SOL].contracts
    assert trader.post("/api/control/exit/" + SOL).json() == {"pending": False}
    assert set(t.exchange.book) == {ETH}
    assert trader.post("/api/control/pause").json()["control"] == "PAUSED"
    quote(trader, ETH, 94)
    assert not t.exchange.book


def test_external_resize_reprices_and_covers_stop(trader):
    t = trader.app.state.trading
    p = arm(t, intel())
    quote(trader, SOL, 100)
    initial = D(p["budget_preview"]["max_loss_usdt"])
    asyncio.run(t.exchange.place(OrderRequest(instrument=SOL, side="buy", size=1, leverage=2), D(100)))
    asyncio.run(t.cycle())
    assert t.engine.control == "PAUSED" and p["external_resize"]
    assert D(p["budget_preview"]["max_loss_usdt"]) > initial
    assert D(p["protected_size"]) == t.exchange.book[SOL].contracts


def test_revalidate_waiting_leg_and_capped_cooldown(trader, settings):
    t = trader.app.state.trading
    raw = intel()
    p = arm(t, raw)
    raw["technical"][SOL] = {**raw["technical"][SOL], "funding_rate_pct": "3"}
    assert not quote(trader, SOL, 100) and p["cancel_reason"]
    risk = RiskManager(settings)
    risk.limits.max_order_notional_usdt = D(400)
    full = D(preview(risk, plan())["contracts"])
    risk.loss_streak = 2
    assert D(preview(risk, plan())["contracts"]) == full / 2


def test_external_add_rechecks_breakeven_and_updates_leverage_once(trader):
    t = trader.app.state.trading
    p = arm(t, intel())
    quote(trader, SOL, 100)
    quote(trader, SOL, 105)
    asyncio.run(t.engine.breakeven(SOL))
    stop = p["stop"]
    assert p["breakeven_protected"]
    pos = t.exchange.book[SOL]
    asyncio.run(t.exchange.place(OrderRequest(instrument=SOL, side="buy", size=pos.contracts, leverage=2), D(108)))
    pos.leverage = 1
    asyncio.run(t.exchange.update_mark(SOL, D(102)))
    asyncio.run(t.cycle())
    assert p["leverage"] == 1 and t.engine.control == "PAUSED"
    assert p["move_pending"] and not p["breakeven_protected"] and p["stop"] == stop
    assert D(p["protected_size"]) == pos.contracts
    t.engine.resume()
    asyncio.run(t.cycle())
    assert t.engine.control == "RUNNING"
    quote(trader, SOL, 106)
    assert p["breakeven_protected"] and D(p["stop"]) > D(stop)
