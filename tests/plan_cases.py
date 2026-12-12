from decimal import Decimal as D

from backend.okx.models import InstrumentRules

SOL = "SOL-USDT-SWAP"
ETH = "ETH-USDT-SWAP"
STRESS = dict(hit_sl_prob=.25, tail_liquidation_prob=.005, expected_value_usdt="10", engine="modal")
FEATURE = dict(atr_pct_4h="2", funding_rate_pct=".01", funding_interval_hours=8, price="100",
               returns_4h=["-.01", ".01", ".02"] * 12, support_7d="98", resistance_7d="110")


def rules(symbol):
    return InstrumentRules(D(".01"), D(".1"), D(".1"), D("1"), symbol.split("-")[0])


def intel():
    universe = [dict(symbol=s, avg_daily_volume_musd=100, calibrated_confidence=.9,
                     direction="LONG", metrics={"rs_vs_btc_7d": 3}) for s in (SOL, ETH)]
    return dict(top_candidates=universe, universe=universe, global_regime=dict(light="GREEN", state="TREND_BULL"),
                data_freshness_ok=True, risk_gate=dict(allow_new_entries=True), technical={s: FEATURE for s in (SOL, ETH)},
                degraded_sources=[], data_age_seconds=30, macro_countdown={}, black_swan_alerts={}, action_bias="SIGNAL")


def plan(symbol=SOL, short=False):
    return dict(instrument=symbol, strategy_type="trend_pullback", direction="short" if short else "long",
                leverage=2, max_risk_pct_equity=".5", entries=[dict(type="limit", price="100", weight="1")],
                hard_stop_loss="105" if short else "95", entry_cancel_rules=dict(ttl_hours=8, red_light=True,
                macro_blackout=True, runaway_price="92" if short else "108"), post_entry_triggers=dict(
                hard_stop_loss=True, take_profit_partial="90" if short else "110", partial_fraction=".5",
                move_sl_to_breakeven=True, take_profit_final="80" if short else "120", intel_risk_exit=True,
                time_stop=24))
