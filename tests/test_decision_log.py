import asyncio
import json
import sys
from contextlib import asynccontextmanager
from decimal import Decimal
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import httpx
import pytest

from backend.integrations.store import IntegrationStore
from backend.plan_simulator import remote_map
from plan_cases import SOL
from test_integrations_and_ai import configure
from test_plan_engine import quote


def test_change_threshold_applies_without_new_candles(trader, settings):
    service = trader.app.state.intel_service
    from intel.models import btc_regime
    from intel.data_pipeline import Market
    now = service.clock()
    regime = dict(btc_regime(Market(), now), light="GREEN")
    service.store.write("config", {"ai_fallback_top_k": 0, "min_confidence_threshold": .62})
    candidate = dict(symbol=SOL, calibrated_confidence=.59, direction="LONG", mtf_alignment="range_neutral")
    service.store.write("latest_snapshot", dict(regime=regime, scanned_at=now, market_timestamp=now,
        core_market_failed=False, candidates=[candidate], universe=[dict(candidate, selected=True, filter_note_zh="入选精选")]))
    assert not service.ai_context()["top_candidates"]
    result = trader.patch("/api/integrations/ai", json=dict(confidence_threshold=.56,
        strategy_prompt="重点看突破", reasoning_effort="high",
        backup=dict(provider="agy_cli", model="", reasoning_effort="xhigh"),
        voters=[dict(provider="gemini_api", model="gemini-2.5-flash", reasoning_effort="medium")]))
    assert result.status_code == 200 and result.json()["confidence_threshold"] == .56
    assert service.ai_context()["top_candidates"] == [candidate]
    state = IntegrationStore(settings).state
    assert state.strategy_prompt == "重点看突破"
    assert (state.ai.reasoning_effort, state.backup.reasoning_effort, state.voters[0].reasoning_effort) == ("high","xhigh","medium")
    assert trader.patch("/api/integrations/ai", json=dict(confidence_threshold=2)).status_code == 422
    trader.patch("/api/integrations/ai", json=dict(confidence_threshold=.7))
    assert not service.ai_context()["top_candidates"]


def test_failed_refresh_records_stage_and_does_not_place(trader, monkeypatch):
    async def unavailable(**kwargs):
        raise RuntimeError("private-upstream-body")
    monkeypatch.setattr(trader.app.state.intel_service, "refresh", unavailable)
    result = trader.post("/api/ai/analyze", json={})
    assert result.status_code == 200 and result.json()["downgraded"]
    assert "刷新行情" in result.json()["summary"] and "private-upstream-body" not in result.text
    assert "unavailable:" in result.json()["failure_at"]
    assert trader.get("/api/ai/logs?kind=errors").json()["items"][0]["audit_id"] == result.json()["audit_id"]
    assert not trader.app.state.trading.active


def test_nonblocking_manual_scan_includes_evidence_without_model(trader, monkeypatch):
    raw = configure(trader, monkeypatch)
    raw.update(scanned_count=221, data_freshness_ok=False, top_candidates=[],
               selection=dict(threshold=.95, core_gaps=["BTC 4H 已收盘 K 线仅 13/43 根"]),
               black_swan_alerts=dict(news_alerts=[dict(severity="HIGH", title="Exchange outage")]))
    ready = Event()

    async def depth():
        await asyncio.to_thread(ready.wait, 2)
        return raw

    monkeypatch.setattr(trader.app.state.trading,"context",depth)
    res = trader.post("/api/ai/analyze", json={"background": True})
    assert res.status_code == 202
    assert trader.get("/api/ai/monitor").json()["running"]["audit_id"] == res.json()["audit_id"]
    assert trader.post("/api/ai/analyze", json={"background":True}).status_code == 409
    ready.set()
    limit = monotonic()+3
    while monotonic() < limit and not trader.get("/api/ai/history").json():
        sleep(.04)
    event = trader.get("/api/ai/logs?kind=manual&q=SOL").json()["items"][0]
    assert event["action"] == "hold" and not event["model_called"]
    facts = event["evidence"]
    assert "13/43" in facts["market_diagnosis"] and "5.00 个百分点" in facts["candidate_comparison"][SOL]
    assert facts["news"][0]["title"] == "Exchange outage"


def test_no_entry_can_request_analysis_but_never_trade(trader, monkeypatch):
    raw = configure(trader, monkeypatch, auto=True)
    raw.update(top_candidates=[], risk_gate=dict(allow_new_entries=False, halt_reasons=["风险静默"]))
    trader.patch("/api/integrations/ai",json=dict(strategy_prompt="强调量价证据",reasoning_effort="high"))
    seen = []
    async def explain(c, **kwargs):
        seen.append(kwargs["system_prompt"])
        return {"text":json.dumps(dict(market_diagnosis="波动扩大", candidate_comparison={SOL:"动能偏弱"},
            bull_case="放量",bear_case="破位",key_levels="105",tool_verification_summary="未开仓"))}
    monkeypatch.setattr(trader.app.state.ai_engine, "complete", explain)
    r = trader.post("/api/ai/analyze", json=dict(auto_execute=True)).json()
    assert "强调量价证据" in seen[0] and r["analysis"]["market_diagnosis"] == "波动扩大"
    assert r["action"] == "hold" and not trader.app.state.trading.active and r["reasoning_effort"] == "high"


def test_automatic_trade_journal_links_execution_and_settlement(trader, monkeypatch):
    raw = configure(trader, monkeypatch, auto=True)
    trader.app.state.trading.raw = raw
    record = asyncio.run(trader.app.state.ai_trader.analyze("新候选",auto_execute=True))
    quote(trader, SOL, 100)
    quote(trader, SOL, 110)
    quote(trader, SOL, 120)
    row = trader.get("/api/ai/logs?kind=closed&q=SOL").json()["items"][0]
    assert row["audit_id"] == record["audit_id"] and row["source"] == "automatic"
    assert row["trade"]["exit_reason"] == "take_profit_final" and Decimal(row["trade"]["net_pnl_usdt"]) > 0
    assert any("第一档止盈成交" in r["detail"] for r in row["events"])


@pytest.mark.parametrize("provider, model, base, field, value", [
    ("openai_compatible","test","https://api.openai.com/v1","reasoning",dict(effort="high")),
    ("openai_compatible","test","https://example.org/v1","reasoning_effort","high"),
    ("gemini_api","gemini-2.5-flash","","thinkingConfig",dict(thinkingBudget=8192)),
    ("gemini_api","gemini-3.1-pro-preview","","thinkingConfig",dict(thinkingLevel="HIGH")),
])
def test_effort_request(trader, provider, model, base, field, value):
    def handler(request):
        body = json.loads(request.content)
        assert body.get("generationConfig",body)[field] == value
        return httpx.Response(200,json=dict(
            output=[dict(type="message",content=[dict(type="output_text",text="OK")])],
            choices=[dict(message=dict(content="OK"))],
            candidates=[dict(content=dict(parts=[dict(thought=True,text="hidden"),dict(text="OK")]))]))
    trader.app.state.ai_engine._http_client_factory = lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler),**kw)
    result = trader.post("/api/integrations/ai/test",json=dict(provider=provider,model=model,base_url=base,
        api_key="fixture-12345",reasoning_effort="high"))
    assert result.json()["reply_preview"] == "OK"


def test_browser_modal_login_and_remote_credentials(trader, settings, monkeypatch):
    manager = trader.app.state.modal_login
    secret = "ts-temporary-secret"
    @asynccontextmanager
    async def connection(*args):
        yield object()
    @asynccontextmanager
    async def link(*args):
        yield ("flow","https://modal.com/login","CODE")
    done = Event()
    async def finish():
        await asyncio.to_thread(done.wait, 3)
        return SimpleNamespace(token_id="ak-id",token_secret=secret,workspace_username="lab")
    async def verify(url, pair):
        assert pair == ("ak-id",secret)
    flow = SimpleNamespace(start=SimpleNamespace(aio=link),finish=SimpleNamespace(aio=finish))
    client = SimpleNamespace(close=lambda:None)
    def credentials(token_id,token_secret):
        assert token_secret == secret
        return client
    def named(app,name,**kwargs):
        assert kwargs["client"] is client
        return SimpleNamespace(map=lambda jobs:jobs, hydrate=lambda:None)
    sdk = SimpleNamespace(Client=SimpleNamespace(anonymous=SimpleNamespace(aio=connection),
        verify=SimpleNamespace(aio=verify),from_credentials=credentials),Function=SimpleNamespace(from_name=named))
    monkeypatch.setitem(sys.modules,"modal",sdk)
    monkeypatch.setitem(sys.modules,"modal.config",SimpleNamespace(config={"server_url":"test"}))
    monkeypatch.setitem(sys.modules,"modal.token_flow",SimpleNamespace(TokenFlow=lambda c:flow))
    monkeypatch.setattr("backend.integrations.modal_login.importlib.util.find_spec",lambda name:True)
    root = "/api/integrations/modal/"
    start = trader.post(root+"login").json()
    assert start["auth_url"] and start["code"] == "CODE"
    done.set()
    limit = monotonic()+3
    while monotonic() < limit and trader.get(root+"status").json()["running"]:
        sleep(.04)
    state = trader.get(root+"status")
    assert state.json()["logged_in"] and state.json()["workspace"] == "lab"
    assert secret not in state.text and secret not in manager.store.path.read_text("utf8")
    assert trader.post(root+"test",json={"app":"demo"}).json()["ok"]
    assert remote_map("demo","replay_trade_plan_history",[1],IntegrationStore(settings).modal_credentials()) == [1]
    assert not trader.post(root+"disconnect").json()["logged_in"]
    assert trader.post(root+"token",json={"token_id":"ak-id","token_secret":secret}).json()["logged_in"]


def test_scheduled_scan_failure_keeps_duration_and_location(trader):
    service = trader.app.state.ai_trader
    try:
        raise TypeError("private-upstream-body")
    except TypeError as exc:
        service.scan_failure(exc, monotonic() - 22)
    response = trader.get("/api/ai/logs?kind=errors")
    row = response.json()["items"][0]
    assert row["source"] == "automatic" and row["model_called"] is False
    assert row["latency_ms"] >= 22000 and "private-upstream-body" not in response.text
    assert "test_scheduled_scan_failure_keeps_duration_and_location:" in row["failure_at"]
