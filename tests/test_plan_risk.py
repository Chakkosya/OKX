import asyncio
from dataclasses import asdict
from decimal import Decimal as D
from time import time

import pytest

from backend import plan_simulator as sim
from backend.okx.models import Account
from backend.risk import RiskManager, RiskViolation, TradePlan, validate_and_size_trade_plan
from plan_cases import SOL, ETH, STRESS, FEATURE, intel, plan, rules


def preview(risk, raw, context=None, active=(), stress=STRESS):
    return validate_and_size_trade_plan(TradePlan(**raw), rules=rules(raw["instrument"]),
        account=Account(D(10000), D(10000), {}), context=context or intel(), active=active,
        stress=stress, risk=risk, feature=FEATURE)


def test_tiers_sizing_and_locks(settings):
    risk = RiskManager(settings)
    p = preview(risk, dict(plan(ETH), leverage=3))
    assert D(p["max_loss_usdt"]) <= 50 and D(p["net_rr"]) > D("1.5")
    assert D(p["contracts"]) % D(".1") == 0 and D(p["funding_usdt"]) > 0
    with pytest.raises(RiskViolation, match="杠杆"):
        preview(risk, dict(plan(), leverage=3))
    context = intel()
    context["global_regime"]["light"] = "YELLOW"
    with pytest.raises(RiskViolation, match="杠杆"):
        preview(risk, plan(), context)
    context = intel()
    context["universe"][0]["avg_daily_volume_musd"] = 1
    with pytest.raises(RiskViolation, match="流动性"):
        preview(risk, plan(), context)
    previous = [dict(instrument=ETH, budget_preview=p)]
    with pytest.raises(RiskViolation, match="同币"):
        preview(risk, plan(ETH), active=previous)
    risk.limits.max_concurrent_plans = 1
    with pytest.raises(RiskViolation, match="并发"):
        preview(risk, plan(), active=previous)
    risk.limits.max_concurrent_plans = 2
    risk.limits.max_portfolio_risk_pct = D(".8")
    with pytest.raises(RiskViolation, match="组合"):
        preview(risk, plan(), active=previous)


@pytest.mark.parametrize("override", [dict(hit_sl_prob=.71), dict(tail_liquidation_prob=.011), dict(expected_value_usdt=0)])
def test_stress_and_net_return(settings, override):
    risk = RiskManager(settings)
    with pytest.raises(RiskViolation, match="压力"):
        preview(risk, plan(), stress={**STRESS, **override})
    with pytest.raises(RiskViolation, match="盈亏比"):
        preview(risk, dict(plan(), hard_stop_loss=90))
    with pytest.raises(RiskViolation, match="强平"):
        preview(risk, dict(plan(), hard_stop_loss=65))


def test_cooling_and_drawdown(settings):
    risk = RiskManager(settings)
    amount = D(preview(risk, plan())["contracts"])
    risk.record_exit(True, time())
    risk.record_exit(True, time())
    with pytest.raises(RiskViolation, match="冷静"):
        preview(risk, plan())
    risk.cooldown_until = 0
    assert D(preview(risk, plan())["contracts"]) <= amount / 2
    risk.record_exit(True, time())
    with pytest.raises(RiskViolation, match="暂停"):
        preview(risk, plan())
    risk.observe(Account(D(1), D(10000), {}), 0)
    risk.observe(Account(D(1), D(9100), {}), 86400)
    assert risk.weekly_halt and not risk.daily_halt


def test_cpu_fallback_and_real_replay(monkeypatch):
    def offline(*args):
        raise TimeoutError
    monkeypatch.setattr(sim, "remote_map", offline)
    job = {**plan(), **FEATURE, "holding_hours": 24, "tp1": "110", "tp2": "120", "rules": asdict(rules(SOL))}
    result, = asyncio.run(sim.batch([job], app="offline"))
    assert result["engine"] == "local_fallback" and result["paths"] == 600
    assert 0 <= result["hit_sl_prob"] <= 1 and D(result["expected_value_usdt"]).is_finite()
    result = asyncio.run(sim.optimize(dict(job, entry_zone=["99", "101"], target_tp="120"), 2, ""))
    assert len(result["grid"]) == 8
    job.update(as_of=50000, sl_pct="5", tp1_pct="10", tp2_pct="20", regime="TREND_BULL", holding_hours=8)
    assert sim.replay(job, {})["win_rate"] is None
    frames = [dict(timestamp=ts, regime="TREND_BULL", prices={SOL: px},
                   factors={SOL: dict(trend_pct=3, metrics=dict(rs_vs_btc_7d=5))})
              for ts, px in [(0, 100), (14400, 112), (28800, 122), (60000, 50)]]
    assert sim.replay(job, dict(frames=frames, funding={SOL: [[28800, .001, 122]]}))["win_rate"] == 1


def test_parallel_modal_slices_merge_actual_tail(monkeypatch):
    import sys
    from types import SimpleNamespace
    class Endpoint:
        @staticmethod
        def map(jobs):
            assert [j["shard"] for j in jobs] == [0, 1, 2, 3]
            return [sim.simulate(job, paths=1000) for job in jobs]
    monkeypatch.setitem(sys.modules, "modal", SimpleNamespace(Function=SimpleNamespace(from_name=lambda *args: Endpoint)))
    job = {**plan(), **FEATURE, "holding_hours": 8, "tp1": "110", "tp2": "120", "rules": asdict(rules(SOL))}
    report, = asyncio.run(sim.batch([job], app="market-intel"))
    assert report["paths"] == 4000 and report["engine"] == "modal"
    assert report["instrument"] == SOL and D(report["cvar_99_usdt"]).is_finite()
    merged = sim.combine([dict(instrument=SOL, paths=100, notional_usdt="1000", stops=10, tails=0, partials=1,
                               reversals=0, total="100", worst=values) for values in (["-20", "-19"], ["-1", "-1"])])
    assert D(merged["cvar_99_usdt"]) == D("19.5")
    assert D(merged["expected_value_usdt"]) == 1
