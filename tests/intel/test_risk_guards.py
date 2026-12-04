import asyncio
from datetime import timedelta

import httpx
import pytest

from intel_fixtures import ETH, NOW, clock, exchange_feed, intel_service
from intel.config import IntelConfig, MacroEvent, utc_iso
from intel.data_pipeline import DataPipeline
from intel.risk_guards import apply_risk_gate, macro_countdown, parse_news_feed, stablecoin_status
from intel.universe import BTC


@pytest.mark.parametrize("cause", ["red", "stale", "macro", "depeg", "news", "confidence"])
def test_each_guard_forces_no_trade(cause):
    context = {
        "global_regime": {"light": "RED" if cause == "red" else "GREEN"},
        "data_freshness_ok": cause != "stale",
        "macro_countdown": {"macro_blackout_active": cause == "macro"},
        "black_swan_alerts": {
            "stablecoin_status": stablecoin_status(0.994 if cause == "depeg" else 1, 1, 0.5, NOW),
            "news_alerts": [{"severity": "HIGH"}] if cause == "news" else [],
        },
        "degraded_sources": [],
    }
    apply_risk_gate(context, [{"calibrated_confidence": 0.6 if cause == "confidence" else 0.9}], .62)
    assert context["action_bias"] == "NO_TRADE"
    assert context["top_candidates"] == []
    assert context["risk_gate"]["allow_new_entries"] is False
    assert context["risk_gate"]["suggested_exposure_multiplier"] == 0
    assert len(context["risk_gate"]["halt_reasons"]) == 1


def test_stablecoin_threshold_and_missing_quote():
    assert stablecoin_status(0.995, 1, 0.5, NOW)["status"] == "WARN"
    assert stablecoin_status(1, 1.006, 0.5, NOW)["status"] == "DEPEG"
    assert stablecoin_status(None, 1, 0.5, NOW)["status"] == "WARN"
    assert stablecoin_status(1, 1.001, 0.5, NOW)["status"] == "OK"


def test_offline_and_custom_macro_windows_cover_before_and_after():
    config = IntelConfig(custom_macro_events=[MacroEvent(title="额外事件", timestamp=utc_iso(NOW + 1800))])
    context = macro_countdown(config, NOW)
    assert context["macro_blackout_active"]
    assert context["next_event"]["hours_until"] == 0.5
    assert macro_countdown(config, NOW + 5400)["macro_blackout_active"]
    assert not macro_countdown(config, NOW + 5401)["macro_blackout_active"]
    next_fomc = next(row for row in context["upcoming_events"] if row["source"] == "FOMC")
    assert next_fomc["timestamp"] == "2026-12-09T19:00:00Z"


def test_news_parser_only_emits_recent_keyword_matches():
    items = [
        ("Exchange hacked and halts withdrawals", NOW - 120),
        ("Rumored insolvency", NOW - timedelta(hours=25).total_seconds()),
        ("Future emergency", NOW + 1),
        ("Hackathon announced", NOW - 60),
    ]
    feed = "<rss><channel>" + "".join(f"<item><title>{title}</title><pubDate>{utc_iso(date)}</pubDate></item>"
                                     for title, date in items) + "</channel></rss>"
    alert, = parse_news_feed("Example", feed, NOW)
    assert alert["matched_keywords"] == ["hack", "halt withdrawals"]
    assert alert["severity"] == "HIGH"


def test_market_degrades_etf_independently_and_filters_universe(exchange_feed):
    transport, flags, _ = exchange_feed

    async def collect():
        async with httpx.AsyncClient(transport=transport) as http:
            return await DataPipeline(http).collect(IntelConfig(), NOW)

    market = asyncio.run(collect())
    assert market.freshness(IntelConfig(), NOW) == (1, True)
    assert market.etf["status"] == "degraded"
    assert "etf_farside" in market.degraded_sources
    assert {row["symbol"] for row in market.universe} == {BTC, ETH, "SOL-USDT-SWAP"}
    assert len(market.open_interest[ETH]) == 100
    flags["bad_tickers"] = True
    market = asyncio.run(collect())
    assert market.freshness(IntelConfig(), NOW) == (None, False)
    flags.update(bad_tickers=False, stale=True, etf_degraded=False)
    market = asyncio.run(collect())
    assert market.freshness(IntelConfig(), NOW) == (6000, False)
    assert market.etf["status"] == "ok"
    assert market.etf["btc_net_flow_musd_7d"] == -123.5


def test_expiry_and_fast_checks_update_an_existing_snapshot(intel_service, exchange_feed, clock):
    _, flags, _ = exchange_feed
    context = asyncio.run(intel_service.refresh())["ai_context"]
    assert context["data_freshness_ok"]
    flags["depeg"] = True
    asyncio.run(intel_service.quick_check("stablecoin"))
    context = intel_service.ai_context()
    assert context["action_bias"] == "NO_TRADE"
    assert context["black_swan_alerts"]["stablecoin_status"]["status"] == "DEPEG"
    assert not context["top_candidates"]
    flags.update(depeg=False, news=True)
    asyncio.run(intel_service.quick_check("stablecoin"))
    asyncio.run(intel_service.quick_check("news"))
    context = intel_service.ai_context()
    assert context["black_swan_alerts"]["stablecoin_status"]["status"] == "OK"
    assert any(item["severity"] == "HIGH" for item in context["black_swan_alerts"]["news_alerts"])
    assert not context["risk_gate"]["allow_new_entries"]
    clock[0] += 5400
    assert intel_service.ai_context()["data_freshness_ok"] is False
