import asyncio
from decimal import Decimal as D

import pytest

from backend.okx.models import Account
from backend.risk import RiskManager, RiskViolation, portfolio
from intel.config import IntelConfig
from intel.orderflow import measure
from intel.universe import rank_universe, BTC
from plan_cases import SOL, ETH, FEATURE, intel, plan
from test_plan_risk import preview
from test_integrations_and_ai import configure


def test_depth_cvd_and_unfillable_order():
    book = dict(ts="10000", bids=[["99", "5"]], asks=[["101", "1"], ["102", "2"]])
    trades = [dict(sz="4", side="buy"), dict(sz="3", side="sell")]
    flow = measure(book, trades, D(2), "long")
    assert D(flow["slippage_bps"]) == 150 and D(flow["cvd_contracts"]) == 1
    assert measure(book, [], D(4), "long")["slippage_bps"] is None


def test_mover_kept_outside_top_by_turnover():
    rows = [dict(symbol=f"X{i}-USDT-SWAP", avg_daily_volume_musd=200-i, volume_multiple=1) for i in range(70)]
    rows[-1]["volume_multiple"] = 10
    ranked = rank_universe(rows, IntelConfig())
    assert len(ranked) == 40 and ranked[0]["symbol"] == BTC and rows[-1] in ranked


def test_correlated_risk_and_daily_profit(settings):
    risk = RiskManager(settings)
    b = preview(risk, plan())
    context = intel()
    context["technical"] = {s: dict(FEATURE, bar_time=1) for s in (SOL, ETH, BTC)}
    active = [dict(instrument=SOL, budget_preview=b)]
    with pytest.raises(RiskViolation, match="相关"):
        preview(risk, plan(ETH), context=context, active=active)
    assert D(portfolio(active, context["technical"])["btc_down_10"]) < 0
    risk.limits.profit_lock_trigger_pct = D(2)
    for equity in ("10000","10300"):
        risk.observe(Account(D(1), D(equity), {}))
    assert risk.profit_locked and D(preview(risk, plan())["contracts"]) <= D(b["contracts"]) / 2
    risk.observe(Account(D(1), D(10100), {}))
    assert risk.profit_halt


def test_ineligible_higher_ev_candidate_does_not_block_second(trader, monkeypatch):
    configure(trader, monkeypatch, selected=ETH)
    t = trader.app.state.trading
    t.risk.limits.max_alt_risk_pct = D(".1")
    record = trader.post("/api/ai/analyze", json={}).json()
    assert not record["tools"][2]["result"]["eligible"]
    assert record["action"] == "create_trade_plan" and record["plan"]["instrument"] == ETH
