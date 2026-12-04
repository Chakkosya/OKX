import httpx
from fastapi.testclient import TestClient
from intel_fixtures import clock, exchange_feed, intel_service

from backend.main import create_app
from intel.api import create_intel_app
from intel.modal_app import MODAL_DEPLOY_SPEC


def test_modal_spec_and_independent_static_app(intel_service, tmp_path):
    assert MODAL_DEPLOY_SPEC["python_version"] == "3.12"
    assert MODAL_DEPLOY_SPEC["app_name"] == "okx-market-intel"
    assert MODAL_DEPLOY_SPEC["min_containers"] == 0
    assert MODAL_DEPLOY_SPEC["scaledown_window"] == 120
    assert MODAL_DEPLOY_SPEC["volume_path"] == "/data"
    assert MODAL_DEPLOY_SPEC["cron"] == {"stablecoin_check": "*/10 * * * *", "news_check": "*/15 * * * *",
                                        "full_scan": "0 * * * *"}
    (tmp_path / "intel.html").write_text("<h1>Intel</h1>", encoding="utf-8")
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "bundle.js").write_text("/* bundle */", encoding="utf-8")
    client = TestClient(create_intel_app(intel_service, tmp_path))
    assert client.get("/").text == "<h1>Intel</h1>"
    assert client.get("/intel.html").text == "<h1>Intel</h1>"
    assert client.get("/assets/bundle.js").text == "/* bundle */"
    assert client.get("/api/v1/ai-context").status_code == 200
    assert client.get("/api/orders").status_code == 404


def test_local_red_light_blocks_buy_and_grid_with_sell_cancel_and_emergency_available(settings, intel_service):
    application = create_app(settings.model_copy(update={"ai_risk_gate_enabled": True}))
    application.state.intel_service = intel_service
    auth = {"Authorization": f"Bearer {settings.app_access_token.get_secret_value()}"}
    order = {"side": "buy", "size": "0.01"}
    with TestClient(application) as client:
        assert client.get("/api/v1/ai-context").status_code == 200
        assert client.get("/api/risk").status_code == 401
        assert client.get("/api/risk", headers=auth).json()["ai_risk_gate"]["allow_new_entries"] is False
        snapshot = {"scanned_at": intel_service.clock(), "market_timestamp": intel_service.clock(),
                    "core_market_failed": False, "regime": {"light": "GREEN"},
                    "candidates": [{"calibrated_confidence": .9}]}
        intel_service.store.write("latest_snapshot", snapshot)
        assert client.post("/api/orders", json=order, headers=auth).status_code == 201
        resting = client.post("/api/orders", json={**order, "price": "98000"}, headers=auth).json()
        snapshot["regime"]["light"] = "RED"
        intel_service.store.write("latest_snapshot", snapshot)
        response = client.post("/api/orders", json=order, headers=auth)
        assert response.status_code == 409
        assert "红灯" in response.json()["detail"]
        assert client.post("/api/strategies/fixed/start", headers=auth).status_code == 409
        assert client.delete(f"/api/orders/{resting['id']}", headers=auth).status_code == 204
        assert client.post("/api/orders", json={**order, "side": "sell"}, headers=auth).status_code == 201
        assert client.post("/api/risk/emergency-stop", headers=auth).json()["kill_switch"] is True


def test_remote_context_takes_precedence_and_unavailability_gates(settings, monkeypatch):
    settings = settings.model_copy(update={"ai_risk_gate_enabled": True,
                                          "ai_context_url": "https://intel.example/api/v1/ai-context"})
    app = create_app(settings)
    fail = [False]

    def handle(request):
        assert str(request.url) == settings.ai_context_url
        if fail[0]:
            raise httpx.ReadTimeout("offline", request=request)
        return httpx.Response(200, json={"risk_gate": {"allow_new_entries": True, "halt_reasons": [],
                                                     "suggested_exposure_multiplier": 0.5}})
    original = httpx.AsyncClient
    monkeypatch.setattr("backend.trading.httpx.AsyncClient",
                        lambda: original(transport=httpx.MockTransport(handle)))
    auth = {"Authorization": f"Bearer {settings.app_access_token.get_secret_value()}"}
    with TestClient(app) as client:
        assert client.get("/api/risk", headers=auth).json()["ai_risk_gate"]["allow_new_entries"] is True
        fail[0] = True
        assert client.get("/api/risk", headers=auth).json()["ai_risk_gate"]["halt_reasons"] == ["市场情报暂不可用"]


def test_remote_context_stale_or_no_trade_fails_closed(settings, monkeypatch):
    settings = settings.model_copy(update={"ai_risk_gate_enabled": True,
                                          "ai_context_url": "https://intel.example/api/v1/ai-context"})
    payload = [
        {"data_freshness_ok": False, "risk_gate": {"allow_new_entries": True, "halt_reasons": [],
                                                   "suggested_exposure_multiplier": 0.5}},
    ]

    def handle(request):
        return httpx.Response(200, json=payload[0])

    original = httpx.AsyncClient
    monkeypatch.setattr("backend.trading.httpx.AsyncClient",
                        lambda: original(transport=httpx.MockTransport(handle)))
    auth = {"Authorization": f"Bearer {settings.app_access_token.get_secret_value()}"}
    with TestClient(create_app(settings)) as client:
        stale_gate = client.get("/api/risk", headers=auth).json()["ai_risk_gate"]
        assert stale_gate["allow_new_entries"] is False
        assert stale_gate["suggested_exposure_multiplier"] == 0.0
        assert "市场情报数据已过期" in stale_gate["halt_reasons"]

        payload[0] = {"action_bias": "NO_TRADE", "data_freshness_ok": True,
                      "risk_gate": {"allow_new_entries": True, "halt_reasons": [],
                                    "suggested_exposure_multiplier": 0.5}}
        no_trade_gate = client.get("/api/risk", headers=auth).json()["ai_risk_gate"]
        assert no_trade_gate["allow_new_entries"] is False
        assert no_trade_gate["suggested_exposure_multiplier"] == 0.0
        assert no_trade_gate["halt_reasons"] == ["市场风控暂停新开仓"]
