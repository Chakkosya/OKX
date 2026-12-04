from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backend.strategy import FixedGridStrategy, GridParams
from backend.strategy.backtest import BacktestRequest, Candle, compare, simulate


class QuotedGrid(FixedGridStrategy):
    def prices(self, anchor, spacing):
        return [(Decimal("100000"), Decimal("100200"))]


def candles(*prices):
    return [
        Candle(time=datetime(2025, 1, 1, tzinfo=timezone.utc) + timedelta(hours=index),
               open=row[0], high=row[1], low=row[2], close=row[3], funding_rate=row[4] if len(row) > 4 else 0)
        for index, row in enumerate(prices)
    ]


def request_for(bars, **kwargs):
    return BacktestRequest(
        candles=bars, evaluation_start=bars[1].time, grid=GridParams(levels=1, order_size="0.01"),
        stop_loss_bps=100, slippage_bps=0, **kwargs,
    )


def test_maker_round_trip_and_same_bar_no_take_profit():
    bars = candles(
        (101000, 101000, 101000, 101000),
        (101000, 101300, 99999, 100100),
        (100100, 100201, 100050, 100110),
    )
    request = request_for(bars)
    result = simulate(request, QuotedGrid(request.grid))
    assert result.net_pnl_usdt == Decimal("1.5996")
    assert result.fees_usdt == Decimal("0.4004")
    assert [(fill.side, fill.liquidity, fill.time) for fill in result.fills] == [
        ("buy", "maker", bars[1].time), ("sell", "maker", bars[2].time),
    ]


def test_taker_stop_is_prioritized_over_same_candle_profit():
    bars = candles(
        (101000, 101000, 101000, 101000),
        (101000, 101300, 99999, 100100),
        (100100, 100800, 99000, 99600),
    )
    request = request_for(bars)
    result = simulate(request, QuotedGrid(request.grid))
    assert result.net_pnl_usdt == Decimal("-10.695")
    assert result.fees_usdt == Decimal("0.695")
    assert result.fills[-1].liquidity == "taker"


def test_funding_gap_slippage_and_drawdown():
    bars = candles(
        (101000, 101000, 101000, 101000),
        (101000, 101300, 99999, 100100),
        (98000, 100900, 97900, 99600, "0.001"),
    )
    request = request_for(bars).model_copy(update={"slippage_bps": 10})
    result = simulate(request, QuotedGrid(request.grid))
    assert result.funding_paid_usdt == Decimal("0.98")
    assert result.fills[-1].price == Decimal("97902")
    assert result.slippage_cost_usdt == Decimal("0.98")
    assert result.open_position == 0
    assert result.final_equity_usdt == Decimal("19977.35049")
    assert result.max_drawdown_pct == (Decimal("20000.8") - result.final_equity_usdt) / Decimal("20000.8") * 100


def test_entry_bar_stop_is_a_loss_and_maker_requires_price_through():
    bars = candles(
        (101000, 101000, 101000, 101000),
        (101000, 102000, 100000, 101000),
        (101000, 102000, 98500, 101000),
    )
    request = request_for(bars)
    result = simulate(request, QuotedGrid(request.grid))
    assert [(fill.time, fill.side) for fill in result.fills] == [(bars[2].time, "buy"), (bars[2].time, "sell")]
    assert result.net_pnl_usdt == Decimal("-10.695")


@pytest.mark.parametrize("funds, cap", [("100", "20000"), ("20000", "999")])
def test_budget_blocks_entry(funds, cap):
    bars = candles((101000, 101000, 101000, 101000), (101000, 101100, 99999, 100000))
    request = request_for(bars, initial_cash=funds, max_exposure=cap)
    result = simulate(request, QuotedGrid(request.grid))
    assert not result.fills
    assert result.final_equity_usdt == Decimal(funds)


def test_comparison_endpoint_uses_same_cap_and_evaluation_window(trader):
    bars = candles(
        (100000, 104000, 99000, 104000), (104000, 104100, 102000, 103000),
        (103000, 103500, 97500, 99000), (99000, 104000, 98500, 103000),
    )
    request = BacktestRequest(candles=bars, evaluation_start=bars[2].time, max_exposure="1500")
    response = trader.post("/api/backtest/compare", json=request.model_dump(mode="json"))
    assert response.status_code == 200
    output = response.json()
    assert Decimal(output["initial_cash"]) == request.initial_cash
    assert Decimal(output["max_exposure"]) == Decimal("1500")
    for result in ("fixed", "adaptive"):
        assert [point["time"] for point in output[result]["equity"]] == [bar.model_dump(mode="json")["time"] for bar in bars[2:]]
        assert len(output[result]["fills"]) >= 1
    comparison = compare(request)
    assert comparison.fixed.fills[0].price != comparison.adaptive.fills[0].price
