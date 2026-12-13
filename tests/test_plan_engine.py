import asyncio
import json
from decimal import Decimal as D
from time import time

import pytest

from backend.okx.models import OrderRequest, TradingError
from backend.trading import TradingService
from plan_cases import SOL, ETH, STRESS, intel, plan, rules
from test_integrations_and_ai import configure


def arm(t, raw, symbol=SOL, short=False, custom=None):
    ex = t.exchange
    ex.instrument_rules[symbol] = rules(symbol)
    t.intel_context = lambda: raw
    proposal = dict(plan=custom or plan(symbol, short), stress=STRESS, replay=dict(sample_size=8))
    t.store.state.ai.execution_mode = "auto"
    asyncio.run(t.engine.submit(proposal, True, raw))
    return t.engine.find(proposal["proposal_id"])


def quote(trader, symbol, price):
    result = trader.post("/api/account/paper-mark", json=dict(instrument=symbol, price=str(price)))
    assert result.status_code == 200
    return {p["instrument"]: p for p in result.json()["positions"]}


def test_two_positions_tp1_breakeven_and_red_exit(trader):
    t = trader.app.state.trading
    raw = intel()
    a, b = arm(t, raw), arm(t, raw, ETH, True)
    quote(trader, SOL, 100)
    opened = quote(trader, ETH, 100)
    assert len(opened) == 2 and opened[ETH]["side"] == "short"
    current = quote(trader, SOL, 110)
    assert D(current[SOL]["contracts"]) * 2 == D(opened[SOL]["contracts"])
    assert a["status"] == "PARTIAL_TP" and current[SOL]["breakeven_protected"]
    stop = D(current[SOL]["effective_stop_loss"])
    assert stop > 100 and len(t.exchange.stops) == 2
    assert SOL not in quote(trader, SOL, stop)
    assert t.trades[0]["exit_reason"] == "breakeven" and D(t.trades[0]["net_pnl_usdt"]) > 0
    raw["global_regime"]["light"] = "RED"
    assert not quote(trader, ETH, 100)
    assert b["exit_reason"] == "intel_risk_exit" and not t.exchange.stops
    journal = trader.get("/api/journal").json()
    assert journal["trades"][0]["instrument"] == ETH
    assert len(json.loads(t.engine.journal.path.read_text("utf8"))["paper"]["trades"]) == 2


def test_short_cost_lock_and_losing_position(trader):
    t = trader.app.state.trading
    raw = intel()
    arm(t, raw)
    arm(t, raw, ETH, True)
    quote(trader, SOL, 99)
    quote(trader, ETH, 100)
    quote(trader, ETH, 98)
    t.exchange.fund(ETH, D("-.001"), int(time()) + 1)
    result = trader.post("/api/control/breakeven").json()
    assert any("仍未" in row["detail"] for row in result["results"])
    assert t.exchange.book[ETH].breakeven_protected and not t.exchange.book[SOL].breakeven_protected
    stop = t.exchange.book[ETH].effective_stop_loss
    assert stop < D("99.9")
    quote(trader, ETH, stop)
    assert D(t.trades[0]["net_pnl_usdt"]) >= 0


def test_stop_retry_restarts_and_never_resumes_early(trader, settings, monkeypatch):
    t = trader.app.state.trading
    raw = intel()
    arm(t, raw)
    arm(t, raw, ETH)
    quote(trader, SOL, 100)
    quote(trader, ETH, 100)
    asyncio.run(t.exchange.place(OrderRequest(instrument=SOL, price=80, side="buy", size=1, leverage=2), D(100)))
    async def offline():
        raise TradingError("offline", 502)
    monkeypatch.setattr(t.exchange, "cancel_all", offline)
    assert trader.post("/api/control/stop-and-close").json()["control"] == "STOP_CLOSING"
    assert trader.post("/api/control/resume").status_code == 409
    restored = TradingService(settings, intel_context=lambda: raw)
    assert restored.engine.control == "STOP_CLOSING"
    with pytest.raises(TradingError):
        restored.ensure_can_trade()
    asyncio.run(restored.cycle())
    assert restored.engine.control == "STOPPED" and not restored.active
    assert not restored.exchange.book and not restored.exchange.stops
    assert not asyncio.run(restored.exchange.open_orders())
    restored.engine.resume()
    restored.ensure_can_trade()


def test_external_close_does_not_reopen_after_restart(trader, settings):
    t = trader.app.state.trading
    raw = intel()
    p = arm(t, raw)
    quote(trader, SOL, 100)
    ex = t.exchange
    asyncio.run(ex.reduce(ex.book[SOL], ex.book[SOL].contracts, "external"))
    restored = TradingService(settings, intel_context=lambda: raw)
    asyncio.run(restored.cycle())
    assert restored.engine.find(p["plan_id"])["status"] == "EXTERNAL_CLOSED"
    assert not restored.exchange.stops and not restored.exchange.book


def test_stop_and_reversal(trader):
    t = trader.app.state.trading
    p = arm(t, intel())
    quote(trader, SOL, 100)
    assert not quote(trader, SOL, 94)
    assert p["exit_reason"] == "hard_stop_loss"
    quote(trader, SOL, 101)
    assert t.trades[-1]["stop_reversal"] and t.risk.loss_streak == 1


def test_approval_once_and_cancel(trader, monkeypatch):
    configure(trader, monkeypatch)
    proposal = trader.post("/api/ai/analyze", json={}).json()["proposal_id"]
    endpoint = f"/api/ai/proposals/{proposal}/execute"
    assert trader.post(endpoint).status_code == 200
    assert trader.post(endpoint).status_code == 409
    assert trader.post(f"/api/ai/plans/{proposal}/cancel").json()["status"] == "CANCELLED"


def test_no_chat_background_wake_and_debounce(trader, monkeypatch):
    raw = configure(trader, monkeypatch, auto=True)
    t = trader.app.state.trading
    t.store.state.auto_wake = True
    t.raw = raw
    async def run():
        now = time()
        await t.runtime.wake_once(now)
        assert not t.active
        await t.runtime.wake_once(now + 4)
        assert t.active[0]["status"] == "ARMED"
        await t.cycle()
        await t.runtime.wake_once(now + 305)
        assert t.active[0]["status"] == "ACTIVE"
        assert len(trader.app.state.ai_trader.history()) == 1
    asyncio.run(run())


def test_stop_limit_waits_then_expires_and_red_cancels(trader):
    t = trader.app.state.trading
    raw = intel()
    req = plan()
    req["entries"] = [dict(type="stop_limit", price="101", trigger_price="100", weight=1)]
    p = arm(t, raw, custom=req)
    assert not quote(trader, SOL, 99)
    p["expires"] = time() - 1
    assert not quote(trader, SOL, 100) and p["status"] == "EXPIRED"
    p = arm(t, raw)
    raw["global_regime"]["light"] = "RED"
    assert not quote(trader, SOL, 100) and p["status"] == "CANCELLED"


def test_shadow_stale_quote_cannot_arm_and_fresh_mark_executes(trader):
    t = trader.app.state.trading
    raw = intel()
    t.intel_context = lambda: raw
    asyncio.run(t.switch_mode("shadow"))
    p = arm(t, raw)
    t.marks[SOL] = D(100)
    asyncio.run(t.cycle())
    assert not t.exchange.book and p["status"] == "ARMED"
    assert {SOL, ETH, "BTC-USDT-SWAP"}.issubset(t.runtime.symbols())
    asyncio.run(t.quote(SOL, D(100)))
    assert t.exchange.book[SOL].contracts and p["status"] == "ACTIVE"
    asyncio.run(t.quote(SOL, D(94)))
    assert not t.exchange.book and p["status"] == "CLOSED"


def test_failed_protection_replacement_retries_without_losing_old_stop(trader, monkeypatch):
    t = trader.app.state.trading
    p = arm(t, intel())
    quote(trader, SOL, 100)
    quote(trader, SOL, 104)
    old = p["algo_id"]
    original = t.exchange.stop
    async def fail(*args):
        raise TradingError("offline", 502)
    monkeypatch.setattr(t.exchange, "stop", fail)
    result = trader.post("/api/control/breakeven", json={"instrument": SOL}).json()
    assert "未确认" in result["results"][0]["detail"]
    assert old in t.exchange.stops and not t.exchange.book[SOL].breakeven_protected
    monkeypatch.setattr(t.exchange, "stop", original)
    asyncio.run(t.cycle())
    assert p["breakeven_protected"] and old not in t.exchange.stops
    assert len(t.exchange.stops) == 1


def test_time_trailing_and_credit_limits(trader):
    t = trader.app.state.trading
    p = arm(t, intel())
    quote(trader, SOL, 100)
    p["opened"] -= 25 * 3600
    quote(trader, SOL, 100)
    assert p["exit_reason"] == "time_stop"
    custom = plan()
    custom["post_entry_triggers"]["trailing_pct"] = "2"
    p = arm(t, intel(), custom=custom)
    quote(trader, SOL, 100)
    quote(trader, SOL, 110)
    quote(trader, SOL, 119)
    quote(trader, SOL, 116)
    assert p["exit_reason"] == "trailing_stop"
    p = arm(t, intel())
    t.risk.limits.max_order_notional_usdt = D(10)
    quote(trader, SOL, 100)
    assert p["budget_preview"]["single_exit_fallback"]
    assert D(quote(trader, SOL, 110)[SOL]["contracts"]) == D(".1")
    assert not quote(trader, SOL, 120)
    assert p["exit_reason"] == "take_profit_final"


def test_drawdown_pause_keeps_exits_active(trader):
    t = trader.app.state.trading
    raw = intel()
    t.risk.limits.max_daily_loss_usdt = D("5")
    arm(t, raw)
    quote(trader, SOL, 100)
    quote(trader, SOL, 99)
    assert t.risk.daily_halt and t.engine.control == "PAUSED"
    assert trader.post("/api/control/resume").status_code == 409
    quote(trader, SOL, 95)
    assert not t.exchange.book and t.trades[0]["exit_reason"] == "hard_stop_loss"


def test_stopped_does_not_report_flat_after_external_reentry(trader):
    t = trader.app.state.trading
    arm(t, intel())
    quote(trader, SOL, 100)
    assert trader.post("/api/control/stop-and-close").json()["control"] == "STOPPED"
    asyncio.run(t.exchange.place(OrderRequest(instrument=SOL, side="buy", size=1, leverage=1), D(100)))
    asyncio.run(t.cycle())
    assert trader.get("/api/control/status").json()["control"] == "PAUSED"
    assert SOL in t.account.positions and t.trading_blocked


def test_stream_subscribes_benchmark_candidates_and_delivers_marks(settings, monkeypatch):
    from backend.runtime import Runtime

    t = TradingService(settings, intel_context=intel)
    t.runtime = Runtime(t, None, None)
    sent = []

    class Feed:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def send(self, message):
            sent.append(json.loads(message))

        async def recv(self):
            if not t.quote_times:
                return json.dumps({"data": [{"instId": SOL, "markPx": "99.12", "ts": str(int(time() * 1000))}]})
            if len(sent) == 1:
                t.raw["top_candidates"] = t.raw["top_candidates"][:1]
                return json.dumps({"data": [{"instId": SOL, "last": "99.11"}]})
            raise asyncio.CancelledError

    monkeypatch.setattr("backend.runtime.websockets.connect", lambda *args, **kwargs: Feed())

    async def run():
        await t.switch_mode("shadow")
        await t.cycle()
        with pytest.raises(asyncio.CancelledError):
            await t.runtime.stream()

    asyncio.run(run())
    assert t.marks[SOL] == D("99.12") and t.last_prices[SOL] == D("99.11")
    assert {(r["instId"], r["channel"]) for r in sent[0]["args"]} == {
        (s, channel) for s in (SOL, ETH, "BTC-USDT-SWAP") for channel in ("tickers", "mark-price")}
    assert sent[1]["op"] == "unsubscribe" and {r["instId"] for r in sent[1]["args"]} == {ETH}
