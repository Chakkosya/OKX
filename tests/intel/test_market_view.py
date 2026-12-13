import asyncio
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from backend.plan_engine import emergency
from intel.api import create_intel_app
from intel.config import IntelConfig, utc_iso
from intel.risk_guards import apply_risk_gate, news_severity, parse_news_feed
from intel.technical import market_macro_view, mtf_alignment
from intel.universe import BTC
from intel_fixtures import ETH, NOW, SOL, clock, exchange_feed, intel_service


@pytest.mark.parametrize("title", [
    "Protocol exploit on a small exchange", "Emergency hearing on Coinbase SEC lawsuit",
    "How to avoid an Ethereum hack", "Binance hack anniversary", "Mt Gox bankruptcy repayments in BTC",
    "FTX bankruptcy payout to Bitcoin holders", "Exchange hacked and halts withdrawals",
])
def test_background_news_only_warns(title):
    assert news_severity(title) == "MEDIUM"


def test_routine_market_news_is_structured_and_separate_from_emergency_feed(intel_service):
    titles = ["Ethereum ETF inflows surge"] * 2 + [f"Solana mainnet upgrade {n}" for n in range(20)]
    feed = "<rss>" + "".join(f"<item><title>{t}</title><pubDate>{utc_iso(NOW)}</pubDate></item>" for t in titles) + "</rss>"
    news = parse_news_feed("RSS", feed, NOW, include_market=True)
    intel_service.store.write("latest_snapshot", dict(news=news, universe=[dict(symbol=ETH), dict(symbol=SOL)]))
    context = intel_service.ai_context()
    first, second, *_ = context["market_news"]
    assert len(context["market_news"]) == 15
    assert first["driver"] == "etf_flow" and first["symbols"] == [ETH] and first["sentiment"] == "positive"
    assert second["driver"] == "project" and second["symbols"] == [SOL]
    assert not context["black_swan_alerts"]["news_alerts"]


def test_news_dismiss_restore_and_expiry(intel_service, clock):
    snapshot = dict(market_timestamp=NOW, core_market_failed=False, regime={"light": "GREEN"},
                    stablecoin_prices=[1, 1], universe=[dict(symbol=BTC, avg_daily_volume_musd=80)],
                    candidates=[dict(symbol=BTC, calibrated_confidence=.8)], degraded_sources=["etf_farside"])
    link = "https://example.org/alerts/42"
    def store_news(title):
        feed = f"<rss><item><title>{title}</title><link>{link}</link><pubDate>{utc_iso(NOW)}</pubDate></item></rss>"
        intel_service.store.write("latest_snapshot", dict(snapshot, news=parse_news_feed("Test", feed, NOW)))

    store_news("Binance emergency hearing")
    raw = intel_service.ai_context()
    assert raw["risk_gate"]["suggested_exposure_multiplier"] == 1
    assert raw["risk_gate"]["caution_reasons"] and not emergency(raw)
    store_news("Binance halts withdrawals after hack")
    raw = intel_service.ai_context()
    assert not raw["risk_gate"]["allow_new_entries"] and not emergency(raw)
    assert emergency(dict(raw, news_emergency_exit=True))
    url = f"/api/v1/intel/news/{quote(link, safe='')}/dismiss"
    with TestClient(create_intel_app(intel_service)) as client:
        assert client.post(url).json()["allow_new_entries"]
        raw = intel_service.ai_context()
        assert raw["black_swan_alerts"]["news_alerts"][0]["dismissed"]
        assert not emergency(dict(raw, news_emergency_exit=True))
        assert not client.delete(url).json()["allow_new_entries"]
        assert client.post(url).json()["allow_new_entries"]
        clock[0] += 6 * 3600
        assert not intel_service.ai_context()["black_swan_alerts"]["news_alerts"]
        asyncio.run(intel_service.quick_check("news"))
        assert not intel_service.store.config().dismissed_news_ids


@pytest.mark.parametrize("cause", ["RED", "DEPEG", "macro", "stale", "HIGH", "MEDIUM", "YELLOW"])
def test_fallback_never_opens_a_closed_gate(cause):
    context = dict(global_regime={"light": cause if cause in ("RED", "YELLOW") else "GREEN"},
                   data_freshness_ok=cause != "stale", macro_countdown=dict(macro_blackout_active=cause == "macro"),
                   black_swan_alerts=dict(stablecoin_status={"status": "DEPEG" if cause == "DEPEG" else "OK"},
                                          news_alerts=[dict(severity="HIGH" if cause == "HIGH" else "MEDIUM")]),
                   degraded_sources=["etf_farside", "alternative_fng", "crypto_rss"])
    apply_risk_gate(context, [dict(symbol=s, calibrated_confidence=c) for s, c in
                              [(SOL, .4), (BTC, .55), (ETH, .53)]], .58, 2)
    gate, picks = context["risk_gate"], context["top_candidates"]
    if cause in ("MEDIUM", "YELLOW"):
        assert [item["symbol"] for item in picks] == [BTC, ETH]
        assert picks[0]["fallback_candidate"] and picks[0]["confidence_gap_pct"] == 3
        assert gate["suggested_exposure_multiplier"] == (.5 if cause == "YELLOW" else 1)
    else:
        assert not gate["allow_new_entries"] and not picks


def test_notify_only_keeps_headlines_and_does_not_halt_replay(intel_service, exchange_feed):
    exchange_feed[1]["news"] = True
    asyncio.run(intel_service.update_config({"news_blackout_enabled": False, "news_emergency_exit": True}))
    context = asyncio.run(intel_service.refresh())["ai_context"]
    assert not context["news_blackout_enabled"] and not context["news_emergency_exit"]
    assert any(item["severity"] == "HIGH" for item in context["black_swan_alerts"]["news_alerts"])
    assert context["risk_gate"]["allow_new_entries"] and context["top_candidates"]
    assert any("仅提醒" in text for text in context["risk_gate"]["caution_reasons"])
    frame = intel_service.store.read("market_history")["frames"][-1]
    assert not frame["halted"] and not frame["emergency_exit"]


def test_market_view_and_majors_scan(intel_service):
    asyncio.run(intel_service.update_config(dict(majors_only=True, major_symbols=[ETH, SOL],
                                                min_confidence_threshold=1)))
    raw = asyncio.run(intel_service.refresh())["ai_context"]
    assert {r["symbol"] for r in raw["universe"]} == {ETH, SOL}
    assert {r["symbol"] for r in raw["top_candidates"]} == {ETH, SOL}
    assert all(r["mtf_alignment"] and r["fallback_candidate"] for r in raw["top_candidates"])
    assert raw["market_macro_view"]["btc_7d_pct"] is not None
    assert raw["market_macro_view"]["ema50_count"] == 2
    assert IntelConfig().ai_fallback_top_k == 2


def test_macro_calculations():
    daily = dict(ema20=120, ema50=110, ema200=100, deviation_ema50_pct=2)
    assert mtf_alignment(daily, dict(deviation_ema20_pct=-1)) == "pullback_in_uptrend"
    assert mtf_alignment(daily, dict(deviation_ema20_pct=1)) == "aligned_bull"
    assert mtf_alignment(dict(daily, deviation_ema50_pct=-1), dict(deviation_ema20_pct=1)) == "counter_trend"
    bearish = dict(daily, ema20=90, ema50=95, deviation_ema50_pct=-1)
    assert mtf_alignment(bearish, dict(deviation_ema20_pct=1)) == "bounce_in_downtrend"
    assert mtf_alignment(bearish, dict(deviation_ema20_pct=-1)) == "aligned_bear"
    assert mtf_alignment({}, {}) == "range_neutral"
    rows = {s: dict(daily=dict(deviation_ema20_pct=v, deviation_ema50_pct=2), change_7d_pct=v,
                    funding_rate_pct=.04, oi_change_24h_pct=10) for s, v in [(BTC, 5), (SOL, -1)]}
    view = market_macro_view(rows, 80)
    assert (view["above_ema20_pct"], view["above_ema50_pct"]) == (50, 100)
    assert view["btc_minus_others_pct"] == 6 and "BTC" in view["rotation_zh"]
    assert view["crowding_level"] == "crowded_long"
    for row in rows.values():
        row["funding_rate_pct"] = -.04
    assert market_macro_view(rows, 30)["crowding_level"] == "crowded_short"
    for row in rows.values():
        row["oi_change_24h_pct"] = -10
    assert market_macro_view(rows, 15)["crowding_level"] == "capitulation"
