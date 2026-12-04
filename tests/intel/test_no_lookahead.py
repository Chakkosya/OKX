from copy import deepcopy
from dataclasses import replace

from intel_fixtures import ETH, NOW, bars_until
from intel.config import IntelConfig
from intel.data_pipeline import FOUR_HOURS, Bar, Market, Observation, align_closed_series, empty_etf, parse_etf_table
from intel.models import btc_regime, extract_factors, select_candidates, Calibrator
from intel.universe import BTC, DAY


def test_future_and_unconfirmed_data_do_not_change_factors_regime_or_candidates():
    universe = [{"symbol": ETH, "avg_daily_volume_musd": 50}]
    market = Market(
        bars_4h={BTC: bars_until(NOW), ETH: bars_until(NOW, trend=0.009)},
        btc_daily=bars_until(NOW - NOW % DAY, count=20, step=DAY),
        funding={BTC: [Observation(NOW - 3600, 0.0001)], ETH: [Observation(NOW - 3600, 0.0)]},
        open_interest={ETH: [Observation(NOW - DAY, 95), Observation(NOW, 112)]},
        fear_greed=[Observation(NOW - 1, 55)], as_of=NOW,
    )
    future = deepcopy(market)
    for symbol, bars in future.bars_4h.items():
        bars.append(Bar(NOW, NOW + FOUR_HOURS, 100, 9999, 1, 9999))
        bars.append(replace(bars[-2], confirm="0", high=99999, close=99999))
        future.funding[symbol].append(Observation(NOW + 1, 0.5))
        future.funding_live[symbol] = Observation(NOW + 1, -0.5)
    future.btc_daily.append(Bar(NOW, NOW + DAY, 1, 9999, 1, 9999))
    future.fear_greed.append(Observation(NOW + 1, 0))
    future.open_interest[ETH].append(Observation(NOW + 1, 1_000_000))
    future.etf = {**empty_etf(), "btc_net_flow_musd_7d": -500_000,
                  "daily": [{"date": "2026-12-06", "btc_musd": -500_000, "eth_musd": None}]}
    first = extract_factors(market, ETH, NOW)
    second = extract_factors(future, ETH, NOW)
    assert first == second
    assert first["metrics"]["oi_change_24h_pct"] > 0
    assert btc_regime(market, NOW) == btc_regime(future, NOW)
    config = IntelConfig()
    expected = select_candidates(universe, {ETH: first}, Calibrator(), config)
    assert expected[0]
    assert select_candidates(universe, {ETH: second}, Calibrator(), config) == expected
    assert align_closed_series(future.bars_4h[ETH], NOW) == market.bars_4h[ETH]


def test_etf_uses_complete_prior_dates_within_seven_days():
    table = "<table>" + "".join(f"<tr><td>{date}</td><td>{flow}</td></tr>" for date, flow in [
        ("27 Nov 2026", "2"), ("28 Nov 2026", "1,000.0"), ("04 Dec 2026", "(230.5)"),
        ("05 Dec 2026", "99"), ("06 Dec 2026", "99"),
    ]) + "</table>"
    assert parse_etf_table(table, NOW) == {"2026-11-28": 1000.0, "2026-12-04": -230.5}
