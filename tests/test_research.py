from time import time
from decimal import Decimal as D
from dataclasses import asdict

from backend import plan_simulator as sim
from backend.risk import RiskManager
from plan_cases import SOL, FEATURE, plan, rules


def test_fills_costs_and_skipped_entries():
    job = {**plan(), **FEATURE, "holding_hours": 24, "tp1": "110", "tp2": "120",
           "rules": asdict(rules(SOL)), "ttl_hours": 3}
    r = sim.simulate(job, 200)
    assert r["fill_prob"] == 1 and 0 < r["partial_fill_prob"] < 1
    assert r["funding_events"] > 0
    high_fee = sim.simulate(dict(job, taker_fee=".003"), 200)
    assert D(high_fee["expected_value_usdt"]) < D(r["expected_value_usdt"])
    job["entries"] = [{"price":"50","weight":"1"}]
    job["hard_stop_loss"] = "48"
    job["ttl_hours"] = 1
    assert sim.simulate(job, 100)["fill_prob"] == 0


def test_intraday_stop_before_target_and_walk_forward():
    job = {**plan(), "as_of": 40 * 86400, "sl_pct":"5", "tp1_pct":"10", "tp2_pct":"20",
           "holding_hours":4, "regime":"TREND_BULL"}
    frames = []
    for i in range(240):
        ts = i * 14400
        frames.append(dict(timestamp=ts, regime="TREND_BULL", prices={SOL:100}, halted=False,
            intraday={SOL:[[ts - 13500, 122, 93, 117]]},
            factors={SOL:dict(trend_pct=3, metrics=dict(rs_vs_btc_7d=5))}))
    r = sim.replay(job, dict(frames=frames))
    assert r["samples_15m"] and r["win_rate"] == 0 and r["windows"]
    assert D(r["windows"][0]["test_mean"]) < 0


def test_model_tracking_and_cost_budget(trader, settings):
    t = trader.app.state.trading
    meter = trader.app.state.ai_trader.meter
    t.store.state.modal_budget_usd = .001
    meter.record([{"cpu_seconds": 100}])
    assert not meter.available() and meter.view()["reports"] == 1
    t.trades.extend([dict(instrument=SOL, strategy_type="range_swing", regime="TEST", net_pnl_usdt="-2",
        stress=dict(expected_value_usdt="4"), fees_usdt="0.01", funding_usdt=".05",
        votes=[dict(model="review", approve=False)], exit_reason="hard_stop_loss", closed_at=time()) for _ in range(20)])
    data = t.engine.journal.attribution(t.risk)
    assert data["models"][0]["correct"] == 20
    assert data["groups"][0]["factor"] == "0.5" and D(data["groups"][0]["net"]) == -40
