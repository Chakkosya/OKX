import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import httpx
import pytest

from backend.integrations.store import IntegrationStore
from backend.plan_simulator import batch, remote_map, simulate, replay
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
    runs = []
    def named(app,name,**kwargs):
        assert kwargs["client"] is client
        def run(jobs):
            runs.append((app, name, len(jobs)))
            if app == "broken":
                raise RuntimeError("worker unavailable " + secret)
            if name == "simulate_trade_plan_batch":
                return [dict(simulate(job, paths=1000), cpu_seconds=.25) for job in jobs]
            return [dict(replay(job, {}), cpu_seconds=.5) if isinstance(job, dict) else job for job in jobs]
        return SimpleNamespace(map=run, hydrate=lambda:None)
    sdk = SimpleNamespace(App=SimpleNamespace(lookup=lambda app, client: None),
        Client=SimpleNamespace(anonymous=SimpleNamespace(aio=connection),
        verify=SimpleNamespace(aio=verify),from_credentials=credentials),Function=SimpleNamespace(from_name=named))
    monkeypatch.setitem(sys.modules,"modal",sdk)
    monkeypatch.setitem(sys.modules,"modal.exception",SimpleNamespace(
        AuthError=ValueError, NotFoundError=LookupError, PermissionDeniedError=PermissionError))
    monkeypatch.setitem(sys.modules,"modal.config",SimpleNamespace(config={"server_url":"test"}))
    monkeypatch.setitem(sys.modules,"modal.token_flow",SimpleNamespace(TokenFlow=lambda c:flow))
    monkeypatch.setattr("backend.integrations.modal_login.importlib.util.find_spec",lambda name:True)
    root = "/api/integrations/modal/"
    start = trader.post(root+"login", json=dict(app="trial")).json()
    assert start["auth_url"] and start["code"] == "CODE"
    done.set()
    limit = monotonic()+3
    while monotonic() < limit and trader.get(root+"status").json()["running"]:
        sleep(.04)
    state = trader.get(root+"status")
    assert state.json()["logged_in"] and state.json()["workspace"] == "lab"
    assert secret not in state.text and secret not in manager.store.path.read_text("utf8")
    assert state.json()["check"]["ok"] and state.json()["check"]["paths"] == 4000
    assert state.json()["check"]["sample_size"] == 0
    assert sorted(runs) == [("trial", "replay_trade_plan_history", 1), ("trial", "simulate_trade_plan_batch", 4)]
    assert manager.meter.view()["reports"] == 0 and manager.meter.view()["seconds"] == 1.5
    assert trader.post(root+"test",json={"app":"demo"}).json()["ok"]
    assert len(runs) == 4
    assert remote_map("demo","replay_trade_plan_history",[1],IntegrationStore(settings).modal_credentials()) == [1]
    assert not trader.post(root+"disconnect").json()["logged_in"]
    login = trader.post(root+"token", json={"token_id":"ak-id", "token_secret":secret, "app":"broken"})
    assert login.json()["logged_in"]
    limit = monotonic()+3
    while monotonic() < limit and trader.get(root+"status").json()["running"]:
        sleep(.04)
    state = trader.get(root+"status")
    assert state.json()["logged_in"] and not state.json()["check"]["ok"]
    assert "压测失败" in state.text and "回放失败" in state.text and "worker unavailable" in state.text
    assert secret not in state.text and manager.meter.view()["failures"] == 0
    manager.store.state.modal_budget_usd = .00001
    count = len(runs)
    assert trader.post(root+"test", json={"app":"demo"}).json()["reason"] == "budget"
    assert len(runs) == count


def test_modal_missing_app_deploys_only_on_request_and_rechecks_both_functions(trader, monkeypatch):
    root = "/api/integrations/modal/"
    body = {"app": "okx-market-intel"}
    store = trader.app.state.integrations
    store.state.modal_token_id, store.state.modal_token_secret = "id", "test-secret"
    calls = []
    started, finish = Event(), Event()
    connection = SimpleNamespace(close=lambda: None)

    def lookup(name, *, client):
        assert name == body["app"] and client is connection
        if not calls:
            raise LookupError()

    def deploy(*, name, client):
        assert name == body["app"] and client is connection
        calls.append("deploy")
        started.set()
        finish.wait(3)

    def function(app, name, *, client):
        assert app == body["app"] and client is connection
        def hydrate():
            calls.append(name)
            if name == "replay_trade_plan_history" and calls.count(name) > 1:
                raise LookupError()
        def run(jobs):
            if name == "replay_trade_plan_history":
                return [{"history_missing": True}]
            return [simulate(job, paths=1000) for job in jobs]
        return SimpleNamespace(hydrate=hydrate, map=run)

    sdk = SimpleNamespace(App=SimpleNamespace(lookup=lookup), Function=SimpleNamespace(from_name=function),
                          Client=SimpleNamespace(from_credentials=lambda *pair: connection))
    monkeypatch.setitem(sys.modules, "modal", sdk)
    monkeypatch.setitem(sys.modules, "modal.config", SimpleNamespace(config={"environment": "main"}))
    monkeypatch.setitem(sys.modules, "modal.exception", SimpleNamespace(
        AuthError=ValueError, NotFoundError=LookupError, PermissionDeniedError=PermissionError))
    monkeypatch.setitem(sys.modules, "intel.modal_app", SimpleNamespace(compute_app=SimpleNamespace(deploy=deploy)))
    monkeypatch.setattr("backend.integrations.modal_login.importlib.util.find_spec", lambda name: True)

    result = trader.post(root+"test", json=body).json()
    assert result["reason"] == "app_not_found" and result["environment"] == "main" and not calls
    assert trader.post(root+"deploy", json=body).json()["state"] == "deploying"
    assert started.wait(2)
    assert trader.post(root+"deploy", json=body).status_code == 409
    assert trader.post(root+"disconnect").status_code == 409
    finish.set()
    limit = monotonic() + 3
    while monotonic() < limit and trader.get(root+"status").json()["running"]:
        sleep(.03)
    status = trader.get(root+"status")
    assert status.json()["state"] == "deployed" and "test-secret" not in status.text
    assert status.json()["check"]["history_missing"] and "本地回放" in status.text
    assert calls == ["deploy", "simulate_trade_plan_batch", "replay_trade_plan_history"]
    assert not store.state.modal_enabled

    result = trader.post(root+"test", json=body).json()
    assert result["reason"] == "missing_functions" and result["missing"] == ["replay_trade_plan_history"]
    from backend.integrations.modal_login import check_modal_app
    assert not check_modal_app(store, body["app"], deploy=True)["ok"]
    assert calls.count("deploy") == 1


def test_modal_runtime_keeps_failure_detail_and_counts_only_real_reports(trader, monkeypatch):
    from backend.modal_usage import ModalUsage
    meter = trader.app.state.ai_trader.meter
    store = meter.t.store
    store.state.modal_token_id, store.state.modal_token_secret = "ak-personal", "ts-personal"
    store.state.tool_timeout_seconds = 80
    monkeypatch.setattr("backend.plan_simulator.simulate", lambda job: {"paths": 600})
    monkeypatch.setattr("backend.plan_simulator.replay", lambda job, history: {"sample_size": 2})
    def remote(app, name, jobs, credentials):
        assert credentials == ("ak-personal", "ts-personal")
        if app == "slow":
            raise TimeoutError()
        if app == "stale":
            return [None]
        if app == "broken":
            raise RuntimeError("ts-personal worker unavailable")
        if name == "replay_trade_plan_history":
            return [{"history_missing": True, "cpu_seconds": .2}]
        return [{"paths": 4000, "cpu_seconds": 1}]
    monkeypatch.setattr("backend.plan_simulator.remote_map", remote)
    slow, = asyncio.run(batch([{}], app="slow", meter=meter))
    assert "60 秒" in slow["fallback_reason"]
    stale, = asyncio.run(batch([{}], app="stale", meter=meter, history={}))
    assert "云端报告格式错误" in stale["fallback_reason"]
    failed, = asyncio.run(batch([{}], app="broken", meter=meter))
    assert failed["engine"] == "local_fallback" and "worker unavailable" in failed["fallback_reason"]
    history, = asyncio.run(batch([{}], app="ready", meter=meter, history={}))
    assert history["engine"] == "local_fallback" and "本地回放" in history["fallback_reason"]
    success, = asyncio.run(batch([{}], app="ready", meter=meter))
    assert success["engine"] == "modal"
    usage = ModalUsage(meter.t).view()
    assert usage["failures"] == 3 and usage["history_misses"] == 1 and usage["reports"] == 1
    assert usage["seconds"] == 1.2 and usage["last_success"]["app"] == "ready"
    assert usage["last_failure"]["app"] == "broken" and usage["last_failure"]["reason"] == failed["fallback_reason"]
    assert "ts-personal" not in json.dumps(usage)


def test_modal_without_history_uses_local_frames(monkeypatch):
    monkeypatch.setattr("backend.plan_simulator.remote_map", lambda *args: [{"history_missing": True}])
    monkeypatch.setattr("backend.plan_simulator.replay", lambda job, history: {"sample_size": len(history["frames"])})
    row, = asyncio.run(batch([{}], app="demo", history=lambda: {"frames": [1, 2]}))
    assert row["engine"] == "local_fallback" and row["sample_size"] == 2
    assert "本地回放" in row["fallback_reason"]


def test_scheduled_scan_failure_keeps_duration_and_location(trader):
    service = trader.app.state.ai_trader
    try:
        raise TypeError("private-upstream-body")
    except TypeError as exc:
        service.scan_failure(exc, monotonic() - 22)
    response = trader.get("/api/ai/logs?kind=errors")
    row = response.json()["items"][0]
    assert row["source"] == "automatic" and row["model_called"] is False
    assert (datetime.fromisoformat(row["completed_at"]) - datetime.fromisoformat(row["created_at"])).total_seconds() >= 22
    assert row["latency_ms"] >= 22000 and "private-upstream-body" not in response.text
    assert "test_scheduled_scan_failure_keeps_duration_and_location:" in row["failure_at"]
