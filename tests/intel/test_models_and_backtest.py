import pytest

from intel_fixtures import ETH, NOW, SOL, bars_until
from intel.backtest_engine import BacktestDataError, BacktestParams, evaluate_window, overfit_check, run_backtest, trade_return
from intel.config import IntelConfig
from intel.data_pipeline import FOUR_HOURS, Market
from intel.models import (
    Calibrator, Example, btc_regime, feature_vector, fit_calibrator, isotonic_predict,
    isotonic_regression, platt_scaling, select_candidates, sigmoid,
)
from intel.paper_tracker import record_scan, settle_records, tracker_view
from intel.universe import BTC, DAY


@pytest.mark.parametrize(("trend", "volatility", "state"), [
    (0.006, 0.001, "TREND_BULL"), (-0.006, 0.001, "TREND_BEAR"),
    (0.0, 0.001, "RANGE_CHOP"), (0.0, 0.11, "EXTREME_RISK"),
])
def test_hmm_regimes(trend, volatility, state):
    market = Market(bars_4h={BTC: bars_until(NOW, trend=trend, volatility=volatility)})
    result = btc_regime(market, NOW)
    assert result["state"] == state
    assert 0 <= result["high_vol_prob_24h"] <= result["high_vol_prob_72h"] <= 1
    assert result["light"] == "RED" if state == "EXTREME_RISK" else result["light"] != "RED"


def test_calibration_algorithms_and_temporal_labels():
    pairs = [(-2, 0), (-1, 1), (0, 0), (0, 0), (1, 1), (2, 1)]
    platt = platt_scaling(pairs)
    iso = isotonic_regression(pairs)
    assert [isotonic_predict(iso, score) for score in range(-2, 3)] == [0, 1 / 3, 1 / 3, 1, 1]
    assert 0 < sigmoid(platt[0] - 2 * platt[1]) < sigmoid(platt[0] + 2 * platt[1]) < 1
    rows = [
        Example(NOW + idx * DAY, NOW + (idx + 1) * DAY, feature_vector(factor(ETH, (-1) ** idx * strength)),
                int(strength > 0))
        for idx in range(20) for strength in (-24, -12, -5, 5, 12, 24)
    ]
    before = NOW + 18 * DAY
    model = fit_calibrator(rows, before)
    mutated = [*rows, *[Example(before - 1, before + 1, (0, 0, 0, 0, 0, 0), 1)] * 100]
    assert model == fit_calibrator(mutated, before)
    assert model.sample_size == 108
    assert model.method in {"platt", "isotonic"}
    assert 0 <= model.predict(factor(ETH, -10)) <= 1
    assert 0 <= model.predict(factor(ETH, 10)) <= 1
    assert fit_calibrator(rows[:10], before).metadata()["fallback_used"] is True


def factor(symbol, strength=15.0, returns=None, direction="LONG"):
    return {"symbol": symbol, "direction": direction, "price": 100.0,
            "returns": returns if returns is not None else {index: index % 3 for index in range(42)},
            "trend_pct": strength,
            "metrics": {"rs_vs_btc_7d": strength, "funding_rate_pct": 0,
                        "oi_change_24h_pct": 10, "atr_pct_4h": 1, "corr_with_btc_7d": 0.5}}


def test_correlation_skips_second_and_promotes_next_candidate():
    tickers = [ETH, SOL, "XRP-USDT-SWAP"]
    rows = [{"symbol": ticker, "avg_daily_volume_musd": 50} for ticker in tickers]
    factors = {ETH: factor(ETH, 25), SOL: factor(SOL, 20),
               tickers[2]: factor(tickers[2], 16, {idx: idx % 5 for idx in range(42)})}
    result, universe = select_candidates(rows, factors, Calibrator(), IntelConfig())
    assert [candidate["symbol"] for candidate in result] == [ETH, tickers[2]]
    assert "已去重" in universe[1]["filter_note_zh"]
    assert result[0]["invalidation"]["price"] == pytest.approx(98)
    assert len(result[0]["reasons_zh"]) == 3


def test_paper_settles_real_quotes_after_each_horizon_and_avoidance():
    records = []
    record_scan(records, {"action_bias": "SIGNAL", "top_candidates": [
        {"symbol": ETH, "direction": "LONG", "reference_price": 100, "calibrated_confidence": 0.8},
        {"symbol": SOL, "direction": "SHORT", "reference_price": 100, "calibrated_confidence": 0.9},
    ]}, NOW)
    record_scan(records, {"action_bias": "NO_TRADE", "global_regime": {"btc_price": 100},
                          "risk_gate": {"halt_reasons": ["红灯"]}}, NOW)
    market = bars_until(NOW + DAY, count=24, step=3600, trend=-0.003)
    settle_records(records, {ETH: 110}, market, NOW + DAY, {ETH: NOW + DAY - 1})
    assert records[0]["return_24h_pct"] is None
    settle_records(records, {ETH: 110, SOL: 90}, market, NOW + DAY)
    settle_records(records, {ETH: 95, SOL: 105}, market, NOW + 3 * DAY)
    report = tracker_view(records)
    assert report["summary"]["total_signals"] == report["summary"]["settled_72h"] == 2
    assert report["summary"]["win_rate_24h"] == 100
    assert report["summary"]["win_rate_72h"] == 0
    assert report["summary"]["avg_return_72h_pct"] == pytest.approx(-5)
    assert report["summary"]["avoidance_accuracy_pct"] == 100
    assert report["equity_curve"][-1]["cumulative_24h_pct"] == pytest.approx(21)
    assert report["records"][0]["avoidance_correct"] is True


def test_backtest_costs_include_both_sides_slippage_and_actual_funding():
    params = BacktestParams(fee_bps=10, slippage_bps=20)
    net, friction = trade_return("LONG", 100, 110, [0.001, 0.002], params)
    assert net == pytest.approx(0.0907002)
    assert friction == pytest.approx(0.0092998)
    short, _ = trade_return("SHORT", 100, 90, [0.001, 0.002], params)
    assert short == pytest.approx(0.0973002)


def test_walk_forward_map_freezes_windows_and_replays_changing_universe():
    frames = []
    for idx in range(37):
        symbol = ETH if idx < 19 else SOL
        frames.append({
            "timestamp": NOW + idx * FOUR_HOURS, "prices": {BTC: 100 + idx, ETH: 100 + idx, SOL: 200 - idx},
            "universe": [{"symbol": symbol, "avg_daily_volume_musd": 50}],
            "factors": {symbol: factor(symbol, 25)}, "halted": False, "exposure_multiplier": 1,
            "selection_config": {},
        })
    rates = [[NOW + idx * FOUR_HOURS, .0001, 111] for idx in range(0, 37, 2)]
    history = {"frames": frames, "funding": {ETH: rates, SOL: rates}}
    mapped = []

    def map_fn(windows):
        mapped.extend(windows)
        return [evaluate_window(window) for window in reversed(windows)]

    params = BacktestParams(lookback_days=7, train_days=2, test_days=1, holding_hours=8)
    now = frames[-1]["timestamp"]
    result = run_backtest(history, params, now, map_fn)
    assert len(mapped) == len(result["window_reports"]) == 4
    assert result["summary"]["total_trades"] == 12
    assert result["summary"]["total_fees_and_funding_pct"] > 0
    assert result["equity_curve"][-1]["btc_benchmark"] > 1
    assert [item["test_start"] for item in result["window_reports"]] == sorted(
        item["test_start"] for item in result["window_reports"]
    )
    for window in mapped:
        assert max(row["timestamp"] for row in window["train"]) < window["test_start"]
        assert min(row["timestamp"] for row in window["test"]) >= window["test_start"]
    assert [row["selected_symbols"] for row in result["window_reports"]] == [[ETH], [ETH], [SOL], [SOL]]
    first_window = mapped[0]
    future_changes = {**first_window, "test": [
        {**row, "halted": True, "factors": {}, "universe": []} for row in first_window["test"]
    ]}
    assert evaluate_window(first_window) == evaluate_window(future_changes)
    assert result["window_reports"][0]["out_of_sample_return_pct"] > 0
    assert result["window_reports"][-1]["out_of_sample_return_pct"] < 0
    one_day = run_backtest(history, params.model_copy(update={"holding_hours": 24}), now)
    assert one_day["summary"]["total_trades"] == 4
    with pytest.raises(BacktestDataError, match="实际资金费率"):
        run_backtest({**history, "funding": {}}, params, now)
    with pytest.raises(BacktestDataError, match="历史巡检跨度不足"):
        run_backtest({"frames": frames[-4:]}, params, now)


@pytest.mark.parametrize(("inside", "outside", "in_return", "out_return", "rating"), [
    (1.2, -0.1, 0.1, -0.01, "HIGH"), (1.1, 0.45, .04, .03, "MEDIUM"), (.8, .75, .03, .02, "LOW"),
])
def test_overfit_levels(inside, outside, in_return, out_return, rating):
    assert overfit_check(inside, outside, in_return, out_return, 10)["level"] == rating
