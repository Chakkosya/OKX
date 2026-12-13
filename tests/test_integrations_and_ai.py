import asyncio
import json
from plan_cases import SOL, ETH, STRESS, intel, plan, rules
from backend.integrations.ai_trader import replay_for, simulation_for, TradePlan
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.integrations import agy_login as agy_login_module
from backend.integrations import ai_engine as ai_engine_module
from backend.integrations.store import decrypt_secret, encrypt_secret
from backend.main import create_app
from backend.okx.client import OkxRestClient

from conftest import TOKEN

NEW_PROTECTED = [
    ("GET", "/api/integrations"),
    ("PATCH", "/api/integrations/okx"),
    ("POST", "/api/integrations/okx/test"),
    ("POST", "/api/integrations/okx/mode"),
    ("PATCH", "/api/integrations/ai"),
    ("POST", "/api/integrations/ai/test"),
    ("GET", "/api/integrations/ai/agy-status"),
    ("POST", "/api/integrations/ai/agy-login/start"),
    ("GET", "/api/integrations/ai/agy-login/status"),
    ("POST", "/api/integrations/ai/agy-login/submit"),
    ("POST", "/api/integrations/ai/agy-login/cancel"),
    ("POST", "/api/ai/analyze"),
    ("POST", "/api/ai/market/refresh"),
    ("POST", "/api/ai/proposals/nonexistent/execute"),
    ("GET", "/api/ai/history"),
    ("GET", "/api/journal"),
    ("GET", "/api/ai/monitor"),
    ("GET", "/api/ai/logs"),
    ("GET", "/api/ai/memory"),
    ("POST", "/api/ai/memory/consolidate"),
    ("PATCH", "/api/ai/memory/rules/example"),
    ("DELETE", "/api/ai/memory/rules/example"),
    ("GET", "/api/integrations/modal/status"),
    ("POST", "/api/integrations/modal/login"),
    ("POST", "/api/integrations/modal/cancel"),
    ("POST", "/api/integrations/modal/disconnect"),
    ("POST", "/api/integrations/modal/token"),
    ("POST", "/api/integrations/modal/test"),
    ("POST", "/api/integrations/modal/deploy"),
    ("POST", "/api/control/pause"),
    ("POST", "/api/control/exit/SOL-USDT-SWAP"),
    ("GET", "/api/control/status"),
    ("POST", "/api/control/breakeven"),
    ("POST", "/api/control/stop-and-close"),
    ("POST", "/api/control/resume"),
    ("GET", "/api/ai/plans"),
    ("POST", "/api/ai/plans/nonexistent/cancel"),
]


@pytest.mark.parametrize("method, path", NEW_PROTECTED)
def test_new_integration_and_ai_routes_require_auth(client, method, path):
    response = client.request(method, path)
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


def test_secret_encryption_roundtrip_and_tamper_detection():
    master = b"0" * 32
    secret = "okx-super-secret-value-9876"
    token = encrypt_secret(secret, master)
    assert token.startswith("enc:v1:")
    assert secret not in token
    assert decrypt_secret(token, master) == secret

    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    last = alphabet.index(token[-1])
    for bit in (1, 4):
        with pytest.raises(ValueError):
            decrypt_secret(token[:-1] + alphabet[last ^ bit], master)


def test_okx_credentials_encrypted_on_disk_masked_in_api_and_partial_update(trader):
    demo_key = "demo-api-key-1234"
    demo_secret = "demo-api-secret-5678"
    demo_pass = "demo-passphrase-9012"
    live_key = "live-api-key-4321"
    live_secret = "live-api-secret-8765"
    live_pass = "live-passphrase-2109"

    res = trader.patch("/api/integrations/okx", json={
        "demo": {"api_key": demo_key, "api_secret": demo_secret, "passphrase": demo_pass},
        "live": {"api_key": live_key, "api_secret": live_secret, "passphrase": live_pass},
    })
    assert res.status_code == 200
    body = res.json()
    assert body["okx"]["demo"]["configured"] is True
    assert body["okx"]["demo"]["api_key_masked"] == "***1234"
    assert body["okx"]["live"]["configured"] is True
    assert body["okx"]["live"]["api_key_masked"] == "***4321"

    for secret in (demo_key, demo_secret, demo_pass, live_key, live_secret, live_pass):
        assert secret not in res.text

    store_file = trader.app.state.integrations.path
    raw_disk = store_file.read_text(encoding="utf-8")
    for secret in (demo_key, demo_secret, demo_pass, live_key, live_secret, live_pass):
        assert secret not in raw_disk

    # Partial update with masked/blank preserves secret while updating api_key.
    res2 = trader.patch("/api/integrations/okx", json={
        "demo": {"api_key": "demo-api-key-9999", "api_secret": "***5678", "passphrase": ""},
    })
    assert res2.status_code == 200
    assert res2.json()["okx"]["demo"]["api_key_masked"] == "***9999"
    assert res2.json()["okx"]["demo"]["api_secret_masked"] == "***5678"
    assert trader.app.state.integrations.effective_okx_credentials("demo").api_secret == demo_secret

    # Clearing demo prevents .env fallback from resurrecting it.
    cleared = trader.patch("/api/integrations/okx", json={"clear_demo": True})
    assert cleared.status_code == 200
    assert cleared.json()["okx"]["demo"]["configured"] is False
    assert cleared.json()["okx"]["demo"]["source"] == "none"


def test_okx_connection_test_and_hot_mode_switching_and_restart_persistence(settings, trader, monkeypatch):
    headers_seen = []

    def transport(request: httpx.Request):
        headers_seen.append((request.url.path, request.headers.get("x-simulated-trading")))
        if request.url.path.endswith("/config"):
            return httpx.Response(200, json={"code": "0", "data": [dict(posMode="net_mode", perm="read,trade")]})
        if request.url.path.endswith("balance"):
            return httpx.Response(200, json={"code": "0", "data": [{"details": [
                {"ccy": "USDT", "cashBal": "15000"},
                {"ccy": "BTC", "cashBal": "0.25"},
            ]}]})
        if request.url.path.endswith("ticker"):
            return httpx.Response(200, json={"code": "0", "data": [{"last": "100000"}]})
        if request.url.path.endswith("orders-pending"):
            return httpx.Response(200, json={"code": "0", "data": []})
        return httpx.Response(200, json={"code": "0", "data": []})

    original = OkxRestClient.from_credentials
    def factory(api_key, api_secret, passphrase, *, simulated, allow_live=False, http=None):
        client = httpx.AsyncClient(transport=httpx.MockTransport(transport), base_url="https://openapi.okx.com")
        return original(
            api_key, api_secret, passphrase, simulated=simulated, allow_live=allow_live, http=client,
        )

    service = trader.app.state.trading
    service._okx_client_factory = factory

    # Save live credentials too (demo already comes from settings fixture).
    trader.patch("/api/integrations/okx", json={
        "live": {"api_key": "live-key-1234", "api_secret": "live-sec-1234", "passphrase": "live-pass-1234"},
    })

    demo_test = trader.post("/api/integrations/okx/test", json={"target": "demo"})
    assert demo_test.status_code == 200 and demo_test.json()["ok"] is True
    assert demo_test.json()["cash_usdt"] == "15000"
    assert any(sim == "1" for _, sim in headers_seen)

    headers_seen.clear()
    live_test = trader.post("/api/integrations/okx/test", json={"target": "live"})
    assert live_test.status_code == 200 and live_test.json()["ok"] is True
    assert all(sim is None for _, sim in headers_seen)

    service.cancel_pending = True
    assert trader.post("/api/integrations/okx/mode", json={"mode": "okx_demo"}).status_code == 409
    service.cancel_pending = False
    service.risk.daily_halt = True
    switched_demo = trader.post("/api/integrations/okx/mode", json={"mode": "okx_demo"})
    assert switched_demo.status_code == 200
    assert switched_demo.json()["mode"] == "okx_demo"
    assert service.risk.day is None
    assert service.risk.daily_halt is False
    assert len(service.marks) == 0

    # Live switch requires confirmation phrase + checkbox.
    bad_live = trader.post("/api/integrations/okx/mode", json={
        "mode": "okx_live", "confirm_phrase": "ENABLE", "acknowledge_live_risk": True,
    })
    assert bad_live.status_code == 400
    bad_live2 = trader.post("/api/integrations/okx/mode", json={
        "mode": "okx_live", "confirm_phrase": "ENABLE LIVE", "acknowledge_live_risk": False,
    })
    assert bad_live2.status_code == 400

    good_live = trader.post("/api/integrations/okx/mode", json={
        "mode": "okx_live", "confirm_phrase": "ENABLE LIVE", "acknowledge_live_risk": True,
    })
    assert good_live.status_code == 200 and good_live.json()["mode"] == "okx_live"

    monkeypatch.setattr(OkxRestClient, "from_credentials", staticmethod(factory))
    with TestClient(create_app(settings)) as restarted:
        restarted.headers.update({"Authorization": f"Bearer {TOKEN}"})
        assert restarted.app.state.trading.mode == "okx_live"
        assert restarted.post("/api/integrations/okx/mode", json={"mode": "paper"}).json()["mode"] == "paper"


def test_okx_live_ui_locked_blocks_live_switch(settings):
    locked = settings.model_copy(update={"okx_live_ui_locked": True})
    with TestClient(create_app(locked)) as client:
        client.headers.update({"Authorization": f"Bearer {TOKEN}"})
        client.patch("/api/integrations/okx", json={
            "live": {"api_key": "live-key-1234", "api_secret": "live-sec-1234", "passphrase": "live-pass-1234"},
        })
        res = client.post("/api/integrations/okx/mode", json={
            "mode": "okx_live", "confirm_phrase": "ENABLE LIVE", "acknowledge_live_risk": True,
        })
        assert res.status_code == 403


def test_ai_engines_ssrf_gemini_openai_and_agy_cli(trader, monkeypatch, tmp_path):
    # 1. OpenAI compatible SSRF protection
    for bad_url in (
        "http://169.254.169.254/latest/meta-data",
        "https://10.0.0.1/v1",
        "http://example.com/v1",
        "file:///etc/passwd",
    ):
        bad = trader.patch("/api/integrations/ai", json={
            "provider": "openai_compatible",
            "base_url": bad_url,
            "model": "gpt-4o-mini",
            "api_key": "sk-test-1234",
        })
        assert bad.status_code == 400

    # 2. Gemini API mock
    seen_gemini = {}

    def gemini_transport(request: httpx.Request):
        seen_gemini["url"] = str(request.url)
        seen_gemini["header_key"] = request.headers.get("x-goog-api-key")
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": "OK"}]}}],
        })

    trader.app.state.ai_engine._http_client_factory = lambda **kw: httpx.AsyncClient(
        transport=httpx.MockTransport(gemini_transport), **kw,
    )
    assert trader.patch("/api/integrations/ai", json={
        "provider": "gemini_api", "model": "gemini-2.5-flash", "api_key": "gem-secret-9999",
    }).status_code == 200
    gemini_test = trader.post("/api/integrations/ai/test")
    assert gemini_test.status_code == 200 and gemini_test.json()["ok"] is True
    assert seen_gemini["header_key"] == "gem-secret-9999"
    assert "gem-secret-9999" not in seen_gemini["url"]
    assert "gem-secret-9999" not in gemini_test.text

    # 3. OpenAI compatible localhost & https mock
    def openai_transport(request: httpx.Request):
        assert request.url.path.endswith("/chat/completions")
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "OK"}}],
        })

    trader.app.state.ai_engine._http_client_factory = lambda **kw: httpx.AsyncClient(
        transport=httpx.MockTransport(openai_transport), **kw,
    )
    assert trader.patch("/api/integrations/ai", json={
        "provider": "openai_compatible",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5",
        "clear_api_key": True,
    }).status_code == 200
    assert trader.post("/api/integrations/ai/test").json()["ok"] is True

    # 4. agy_cli headless subprocess mock
    recorded = {}

    class FakeProc:
        returncode = 0

        async def communicate(self):
            return json.dumps({"response": "OK"}).encode(), b""

        def kill(self):
            pass

        async def wait(self):
            return 0

    async def fake_exec(*args, **kwargs):
        recorded["args"] = args
        recorded["env"] = kwargs.get("env", {})
        return FakeProc()

    fake_bin = tmp_path / "agy-fake"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(ai_engine_module, "resolve_agy_binary", lambda p: str(fake_bin))
    monkeypatch.setattr(ai_engine_module.asyncio, "create_subprocess_exec", fake_exec)

    assert trader.patch("/api/integrations/ai", json={
        "provider": "agy_cli", "model": "gemini-2.5-pro", "agy_binary_path": str(fake_bin), "reasoning_effort":"xhigh",
    }).status_code == 200
    agy_test = trader.post("/api/integrations/ai/test")
    assert agy_test.status_code == 200 and agy_test.json()["ok"] is True
    assert recorded["args"][0] == str(fake_bin)
    assert "-p" in recorded["args"]
    assert "--output-format" in recorded["args"]
    assert "json" in recorded["args"]
    assert "--model" in recorded["args"]
    assert recorded["args"][recorded["args"].index("--effort")+1] == "xhigh"
    assert recorded["env"]["HOME"].endswith("agy-home")


def test_agy_login_status_missing_binary_and_controlled_session(trader, monkeypatch):
    monkeypatch.setattr(agy_login_module, "resolve_agy_binary", lambda p: None)
    status_res = trader.get("/api/integrations/ai/agy-status")
    assert status_res.status_code == 200
    assert status_res.json()["installed"] is False
    assert trader.post("/api/integrations/ai/agy-login/start").status_code == 400

    # Mock installed agy login process
    class FakeStdout:
        def __init__(self):
            self.chunks = [b"Open https://accounts.google.com/o/oauth2/auth?code_challenge=abc\n", b""]

        async def read(self, n):
            return self.chunks.pop(0) if self.chunks else b""

    class FakeStdin:
        def __init__(self):
            self.written = []

        def write(self, data):
            self.written.append(data)

        async def drain(self):
            pass

    fake_proc = SimpleNamespace(
        returncode=None,
        stdout=FakeStdout(),
        stdin=FakeStdin(),
        terminate=lambda: setattr(fake_proc, "returncode", 0),
        kill=lambda: setattr(fake_proc, "returncode", -9),
    )

    async def wait_proc():
        fake_proc.returncode = 0
        return 0

    fake_proc.wait = wait_proc

    async def fake_start_exec(*args, **kwargs):
        assert args[1:] == ("login", "--no-browser")
        return fake_proc

    monkeypatch.setattr(agy_login_module, "resolve_agy_binary", lambda p: "/usr/bin/agy")
    monkeypatch.setattr(agy_login_module.asyncio, "create_subprocess_exec", fake_start_exec)

    started = trader.post("/api/integrations/ai/agy-login/start")
    assert started.status_code == 200
    assert started.json()["auth_url"].startswith("https://accounts.google.com/")
    assert trader.get("/api/integrations/ai/agy-login/status").status_code == 200
    assert trader.post("/api/integrations/ai/agy-login/cancel").status_code == 200


def test_official_responses_draft_and_redacted_errors(trader):
    key = "draft-not-persisted"
    def handler(request):
        assert request.url.path == "/v1/responses"
        assert request.headers["authorization"] == f"Bearer {key}"
        body = json.loads(request.content)
        assert "temperature" not in body and body["store"] is False
        if body["model"] == "quota":
            return httpx.Response(429, json={"error": {"code": "insufficient_quota", "message": key}})
        return httpx.Response(200, json={"output": [{"type": "message", "content": [{"type": "output_text", "text": "OK"}]}]})
    trader.app.state.ai_engine._http_client_factory = lambda **kw: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), **kw)
    draft = dict(provider="openai_compatible", model="test", base_url="https://api.openai.com/", api_key=key)
    assert trader.post("/api/integrations/ai/test", json=draft).json()["ok"]
    failed = trader.post("/api/integrations/ai/test", json={**draft, "model": "quota"})
    assert "429" in failed.text and "额度" in failed.text and key not in failed.text
    assert trader.get("/api/integrations").json()["ai"]["provider"] == "agy_cli"


def configure(trader, monkeypatch, *, selected=SOL, approve=True, changed=False, auto=False):
    t = trader.app.state.trading
    raw = intel()
    t.intel_context = lambda: raw
    for s in (ETH, SOL):
        t.exchange.instrument_rules[s] = rules(s)
        t.exchange.marks[s] = Decimal("100")
    cfg = dict(provider="openai_compatible", model="primary", base_url="https://api.openai.com/v1",
               api_key="primary-key-1234", modal_enabled=True, voting=True, auto_wake=False,
               execution_mode="auto" if auto else "advisory",
               voters=[dict(provider="gemini_api", model="voter", api_key="second-secret-1234")])
    response = trader.patch("/api/integrations/ai", json=cfg)
    assert response.status_code == 200
    assert "second-secret" not in response.text and "second-secret" not in t.store.path.read_text("utf8")
    analysis = dict(market_diagnosis="趋势", candidate_comparison={SOL: "收益较高", ETH: "收益偏低"},
                    bull_case="强势", bear_case="高波动", key_levels="100", tool_verification_summary="净期望为正")
    chosen = plan(selected)
    if changed:
        chosen["hard_stop_loss"] = "94"
    replies = [dict(type="tool_call", tool="compare_candidates", args=dict(symbols=[ETH, SOL])),
               *(dict(type="tool_call", tool="simulate_trade_plan",
                      args=simulation_for(TradePlan(**plan(s))).model_dump(mode="json")) for s in (ETH, SOL)),
               dict(type="final_decision", action="create_trade_plan", plan=chosen, summary="做多", analysis=analysis),
               dict(approve=approve, reason="评审")]
    async def complete(config, **kwargs):
        return dict(text=json.dumps(replies.pop(0)))
    def remote(app, name, jobs):
        job = jobs[0]
        assert app == "okx-market-intel"
        if name == "replay_trade_plan_history":
            return [dict(sample_size=9, win_rate=.6)]
        return [{**STRESS, "notional_usdt": "1000", "cvar_99_usdt": "50", "expected_value_usdt": "10" if job["instrument"] == SOL else "4"}]
    monkeypatch.setattr(trader.app.state.ai_engine, "complete", complete)
    monkeypatch.setattr("backend.plan_simulator.remote_map", remote)
    return raw


@pytest.mark.parametrize("selected,approve,changed,success", [(SOL, True, False, True), (ETH, True, False, False),
                                                            (SOL, False, False, False), (SOL, True, True, False)])
def test_react_market_comparison_and_vote(trader, monkeypatch, selected, approve, changed, success):
    raw = configure(trader, monkeypatch, selected=selected, approve=approve, changed=changed)
    ctx = asyncio.run(trader.app.state.ai_trader._build_context())
    for k in ("global_regime", "top_candidates", "universe", "macro_countdown", "black_swan_alerts",
              "degraded_sources", "data_age_seconds"):
        assert ctx["intel_snapshot"][k] == raw[k]
    result = trader.post("/api/ai/analyze", json={}).json()
    assert [r["tool"] for r in result["tools"][:3]] == ["compare_candidates", "simulate_trade_plan", "simulate_trade_plan"]
    assert (result["action"] == "create_trade_plan") == success, result
    if success:
        assert result["stress"]["engine"] == result["replay"]["engine"] == "modal"
        notional = Decimal(result["budget_preview"]["notional_usdt"])
        assert Decimal(result["stress"]["expected_value_usdt"]) == notional / 100
        assert Decimal(result["stress"]["cvar_99_usdt"]) == notional / 20
        assert result["tools"][2]["result"]["expected_value_usdt"] == "10"
        assert all(step["result"]["replay"]["sample_size"] == 9 for step in result["tools"][1:3])
        assert result["budget_preview"]["instrument"] == SOL and len(result["votes"]) == 2
    assert trader.post("/api/ai/analyze", json=dict(auto_execute=True)).status_code == 403


def test_invalid_react_and_unapproved_tool_hold(trader, monkeypatch):
    configure(trader, monkeypatch)
    for reply in ["bad", '{"type":"tool_call","tool":"exec","args":{}}']:
        async def complete(*args, **kwargs):
            return {"text": reply}
        monkeypatch.setattr(trader.app.state.ai_engine, "complete", complete)
        assert trader.post("/api/ai/analyze", json={}).json()["action"] == "hold"


def test_replay_percentages_keep_decimal_precision():
    data = plan()
    data["entries"][0]["price"] = "100.17"
    params = replay_for(simulation_for(TradePlan(**data)))
    assert params.sl_pct == Decimal("517") / Decimal("100.17")
