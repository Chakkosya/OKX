import asyncio
from threading import Event

import httpx
from fastapi.testclient import TestClient

from intel_fixtures import NOW, clock, exchange_feed, intel_service
from intel.api import create_intel_app
from intel.backtest_engine import empty_backtest
from intel.config import IntelStore, utc_iso

ROOT = "/api/v1/intel"


def test_schema_and_public_endpoints(intel_service, exchange_feed):
    with TestClient(create_intel_app(intel_service)) as client:
        context = client.get("/api/v1/ai-context").json()
        assert set(context) == {"schema_version", "timestamp", "data_freshness_ok", "data_age_seconds",
                                "degraded_sources", "global_regime", "risk_gate", "macro_countdown",
                                "black_swan_alerts", "action_bias", "top_candidates", "universe", "technical",
                                "min_avg_daily_volume_musd", "scanned_count", "selection", "news_blackout_enabled", "news_emergency_exit", "market_macro_view", "market_news"}
        assert set(context["global_regime"]) == {
            "light", "state", "state_label_zh", "risk_score_0_100", "high_vol_prob_24h", "high_vol_prob_72h",
            "fear_greed_index", "fear_greed_label", "btc_price", "etf_7d_summary",
        }
        assert set(context["global_regime"]["etf_7d_summary"]) == {
            "status", "btc_net_flow_musd_7d", "eth_net_flow_musd_7d", "trend_label_zh", "daily",
        }
        assert set(context["risk_gate"]) == {"allow_new_entries", "suggested_exposure_multiplier", "halt_reasons",
                                             "caution_reasons", "plain_summary_zh"}
        assert set(context["macro_countdown"]) == {
            "macro_blackout_active", "blackout_before_hours", "blackout_after_hours", "next_event", "upcoming_events",
        }
        assert set(context["black_swan_alerts"]) == {"stablecoin_status", "news_alerts"}
        assert set(context["black_swan_alerts"]["stablecoin_status"]) == {
            "status", "usdt_price", "usdc_price", "max_deviation_pct", "threshold_pct", "checked_at",
        }
        assert context["timestamp"] is None
        assert context["action_bias"] == "NO_TRADE"
        assert not exchange_feed[2]
        assert client.get(f"{ROOT}/health").json()["status"] == "ok"
        initial = client.get(f"{ROOT}/dashboard").json()
        assert set(initial) == {"ai_context", "universe", "cooldowns", "model_meta"}
        tracker = client.get(f"{ROOT}/tracker").json()
        assert set(tracker) == {"summary", "equity_curve", "records"}
        assert tracker["summary"]["total_signals"] == 0
        assert client.get(f"{ROOT}/backtest/latest").json() == empty_backtest()
        scan = client.post(f"{ROOT}/refresh")
        assert scan.status_code == 200
        assert scan.headers["Cache-Control"] == "no-store"
        assert scan.json()["ai_context"]["data_freshness_ok"]
        assert "okx_market" not in scan.json()["ai_context"]["degraded_sources"]
        assert scan.json()["cooldowns"]["refresh_remaining_sec"] == 30
        assert client.get(f"{ROOT}/tracker").json()["records"]
        candidate = scan.json()["ai_context"]["top_candidates"][0]
        feature = scan.json()["ai_context"]["technical"][candidate["symbol"]]
        assert feature["h4"]["ema200"] and feature["daily"]["ema200"]
        assert len(feature["returns_4h"]) == 42 and feature["funding_interval_hours"] == 8
        assert set(candidate) == {"symbol", "direction", "calibrated_confidence", "composite_score",
                                  "reference_price", "mtf_alignment", "invalidation", "reasons_zh", "volatility_advice_zh", "metrics"}
        assert set(candidate["invalidation"]) == {"price", "rule_zh"}
        assert set(candidate["metrics"]) == {"rs_vs_btc_7d", "funding_rate_pct", "oi_change_24h_pct",
                                             "atr_pct_4h", "corr_with_btc_7d"}
        archive = intel_service.store.read("market_history")
        assert len(archive["frames"]) == 1
        assert any(mark is not None for _, _, mark in archive["funding"][candidate["symbol"]])


def test_cooldowns_are_persisted_and_validated(intel_service, clock):
    app = create_intel_app(intel_service)
    with TestClient(app) as client:
        for path in ("refresh", "notify/test", "backtest"):
            response = client.post(f"{ROOT}/{path}")
            assert response.status_code == (422 if path == "backtest" else 200)
            again = client.post(f"{ROOT}/{path}")
            assert again.status_code == 429
            assert again.headers["Retry-After"] == "30"
        assert set(intel_service.store.read("cooldowns")) == {"refresh", "notify", "backtest"}
    from intel.service import IntelService
    cold = IntelService(intel_service.store, clock=lambda: clock[0], transport=intel_service.transport)
    clock[0] += 29.1
    with TestClient(create_intel_app(cold)) as client:
        response = client.post(f"{ROOT}/refresh")
        assert response.status_code == 429
        assert response.headers["Retry-After"] == "1"
        clock[0] += 0.9
        assert client.post(f"{ROOT}/refresh").status_code == 200


def test_backtest_holds_global_service_lock_until_result_saved(intel_service, monkeypatch):
    entered, release = Event(), Event()
    result = {**empty_backtest(), "run_id": "offline-test"}

    def run(history, params, now, mapper):
        entered.set()
        assert release.wait(5)
        assert params.holding_hours == 48
        return result

    monkeypatch.setattr("intel.service.run_backtest", run)

    async def exercise():
        app = create_intel_app(intel_service)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            active = asyncio.create_task(client.post(f"{ROOT}/backtest", json={"holding_hours": 48}))
            try:
                assert await asyncio.to_thread(entered.wait, 3)
                state = (await client.get(f"{ROOT}/dashboard")).json()
                assert state["cooldowns"]["backtest_running"] is True
                second = await client.post(f"{ROOT}/backtest")
                assert second.status_code == 409
            finally:
                release.set()
            assert (await active).json() == result
            assert (await client.get(f"{ROOT}/backtest/latest")).json() == result
            assert (await client.post(f"{ROOT}/backtest")).status_code == 429

    asyncio.run(exercise())


def test_presets_macro_crud_and_notification_masking(intel_service, exchange_feed):
    token = "telegram-token-1234"
    secret = "https://hooks.test/generic-secret-5678"
    feishu = "https://hooks.test/feishu-secret-5678"
    dingtalk = "https://hooks.test/dingtalk-secret-5678"
    with TestClient(create_intel_app(intel_service)) as client:
        original = client.get(f"{ROOT}/config").json()
        assert original["preset"] == "balanced"
        assert not original["notifications"]["has_generic"]
        for preset, threshold in (("conservative", .72), ("active", .57), ("balanced", .62)):
            response = client.post(f"{ROOT}/config/preset/{preset}")
            assert response.status_code == 200
            assert response.json()["min_confidence_threshold"] == threshold
        response = client.patch(f"{ROOT}/config", json={"universe_size": 19,
                                "notifications": {"telegram_bot_token": token, "telegram_chat_id": "42",
                                                  "generic_webhook_url": secret, "feishu_webhook_url": feishu,
                                                  "dingtalk_webhook_url": dingtalk}})
        assert response.json()["preset"] == "custom"
        masked = response.json()["notifications"]
        assert all(value not in response.text for value in (token, secret, feishu, dingtalk))
        assert masked["telegram_bot_token"] == "***1234" and masked["has_telegram"]
        assert masked["generic_webhook_url"] == "***5678" and masked["has_generic"]
        assert client.patch(f"{ROOT}/config", json={"notifications": masked}).status_code == 200
        assert intel_service.store.config().notifications.telegram_bot_token == token
        assert token not in client.get(f"{ROOT}/config").text
        notified = client.post(f"{ROOT}/notify/test").json()
        assert {row["channel"] for row in notified["results"] if row["ok"]} == {"telegram", "generic", "feishu", "dingtalk"}
        assert any(str(req.url) == secret for req in exchange_feed[2])
        cleared = client.patch(f"{ROOT}/config", json={"notifications": {"clear_generic": True,
                                                                         "clear_telegram": True, "clear_feishu": True,
                                                                         "clear_dingtalk": True}}).json()
        assert cleared["notifications"]["generic_webhook_url"] == ""
        assert not cleared["notifications"]["has_telegram"]
        assert not cleared["notifications"]["has_feishu"] and not cleared["notifications"]["has_dingtalk"]
        invalid = client.patch(f"{ROOT}/config", json={"universe_size": 51})
        assert invalid.status_code == 422
        event = client.post(f"{ROOT}/macro-events", json={"title": "线下风险事件", "timestamp": utc_iso(NOW + 60)})
        assert event.status_code == 201
        event_id = event.json()["id"]
        assert client.get("/api/v1/ai-context").json()["macro_countdown"]["macro_blackout_active"]
        assert client.delete(f"{ROOT}/macro-events/{event_id}").json() == {"ok": True}
        assert client.delete(f"{ROOT}/macro-events/{event_id}").status_code == 404
        assert not client.get("/api/v1/ai-context").json()["macro_countdown"]["macro_blackout_active"]


def test_store_replaces_file_and_invokes_volume_hooks(tmp_path):
    events = []
    store = IntelStore(tmp_path, commit=lambda: events.append("commit"), reload=lambda: events.append("reload"))
    store.write("config", {"preset": "balanced"})
    store.write("config", {"preset": "active"})
    assert store.config().preset == "active"
    assert events == ["commit", "commit", "reload"]
    assert [path.name for path in tmp_path.iterdir()] == ["config.json"]


def test_standalone_security_headers_and_ssrf_url_validation(intel_service):
    with TestClient(create_intel_app(intel_service)) as client:
        response = client.get("/api/v1/ai-context")
        assert response.status_code == 200
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["Cache-Control"] == "no-store"

        for bad_url in (
            "http://hooks.test/a",
            "https://localhost/a",
            "https://127.0.0.1/a",
            "https://169.254.169.254/latest",
        ):
            assert client.patch(f"{ROOT}/config", json={"remote_macro_calendar_url": bad_url}).status_code == 422
            assert client.patch(f"{ROOT}/config", json={"notifications": {"generic_webhook_url": bad_url}}).status_code == 422


def test_stablecoin_boundary_not_sticky_and_dashboard_threshold_note(intel_service):
    config = intel_service.store.config()
    snapshot = {"stablecoin_prices": [0.995, 1.0], "stablecoin_checked_at": NOW - 60}
    intel_service._save_stablecoins(snapshot, (None, 1.0), NOW, config)
    assert snapshot["stablecoin_prices"][0] is None

    intel_service.store.write("latest_snapshot", {
        "scanned_at": NOW,
        "market_timestamp": NOW,
        "core_market_failed": False,
        "stablecoin_prices": [1.0, 1.0],
        "stablecoin_checked_at": NOW,
        "news": [],
        "news_degraded": False,
        "degraded_sources": [],
        "regime": {"light": "GREEN", "state": "TREND_BULL", "state_label_zh": "多头趋势",
                   "risk_score_0_100": 20, "high_vol_prob_24h": 0.1, "high_vol_prob_72h": 0.2,
                   "fear_greed_index": 55, "fear_greed_label": "中性", "btc_price": 100000,
                   "etf_7d_summary": {"status": "ok", "btc_net_flow_musd_7d": 10, "eth_net_flow_musd_7d": 5,
                                      "trend_label_zh": "BTC ETF 净流入", "daily": []}},
        "candidates": [
            {"symbol": "ETH-USDT-SWAP", "direction": "LONG", "calibrated_confidence": 0.85,
             "composite_score": 80, "reference_price": 3000, "invalidation": {"price": 2900, "rule_zh": "止损"},
             "reasons_zh": [], "volatility_advice_zh": "", "metrics": {}},
            {"symbol": "SOL-USDT-SWAP", "direction": "LONG", "calibrated_confidence": 0.65,
             "composite_score": 70, "reference_price": 150, "invalidation": {"price": 140, "rule_zh": "止损"},
             "reasons_zh": [], "volatility_advice_zh": "", "metrics": {}},
        ],
        "universe": [
            {"symbol": "ETH-USDT-SWAP", "selected": True, "calibrated_confidence": 0.85, "filter_note_zh": "入选精选"},
            {"symbol": "SOL-USDT-SWAP", "selected": True, "calibrated_confidence": 0.65, "filter_note_zh": "入选精选"},
        ],
    })
    intel_service.store.write("config", {**config.model_dump(mode="json"), "min_confidence_threshold": 0.72})
    board = intel_service.dashboard()
    notes = {row["symbol"]: row["filter_note_zh"] for row in board["universe"]}
    assert notes["ETH-USDT-SWAP"] == "入选精选"
    assert notes["SOL-USDT-SWAP"] == "置信度未达到门槛"


def test_held_contract_indicators_are_private_and_do_not_extend_entry_pool(intel_service):
    symbol = "BTC-USDT-SWAP"
    features = asyncio.run(intel_service.holding_features({symbol: 99000}))
    row = features[symbol]
    assert row["daily"]["ema200"] and row["h4"]["rsi14"] is not None
    assert len(row["returns_4h"]) == 42 and row["avg_daily_volume_musd"] > 0
    assert row["calibrated_confidence"] is None
    public = intel_service.ai_context()
    assert not public["technical"] and not public["universe"]


def test_refresh_after_four_hours_merges_persisted_and_new_funding(intel_service, clock):
    from intel.data_pipeline import FOUR_HOURS
    from intel.universe import BTC

    async def exercise():
        await intel_service.refresh(scheduled=True)
        store = intel_service.store
        first = store.read("market_history")["funding"][BTC]
        clock[0] += FOUR_HOURS
        await intel_service.refresh(scheduled=True, manual_scan=True)
        middle = store.read("market_history")
        assert len(middle["frames"]) == 2
        assert middle["funding"][BTC][0] == first[0]
        assert middle["funding"][BTC][-1][0] > first[-1][0]
        clock[0] += FOUR_HOURS
        result = await intel_service.refresh(scheduled=True)
        after = store.read("market_history")
        assert len(after["frames"]) == 3 and result["ai_context"]["data_freshness_ok"]
        for points in after["funding"].values():
            timestamps = [row[0] for row in points]
            assert timestamps == sorted(set(timestamps))
        assert after["funding"][BTC][-1][2] is not None
        assert intel_service.snapshot()["scanned_at"] == clock[0]

    asyncio.run(exercise())


def test_archive_failure_does_not_append_unpublished_signals(intel_service, monkeypatch):
    import pytest

    def unavailable(*args):
        raise OSError("unavailable")

    monkeypatch.setattr(intel_service, "_archive", unavailable)
    with pytest.raises(OSError):
        asyncio.run(intel_service.refresh(scheduled=True))
    assert not intel_service.store.read("signals_ledger", [])
    assert not intel_service.snapshot()
