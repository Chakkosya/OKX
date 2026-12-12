import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.integrations.store import IntegrationStore
from backend.okx.models import TradingError
from plan_cases import SOL, ETH, intel
from test_integrations_and_ai import configure
from test_plan_engine import arm, quote


def test_position_quotes_only_change_account_revision(trader):
    t = trader.app.state.trading
    t.raw = intel()
    arm(t, t.raw)
    quote(trader, SOL, 100)
    details = t.details_revision
    revision = t.revision
    asyncio.run(t.quote(SOL, Decimal("101")))
    assert t.revision > revision and t.details_revision == details
    assert trader.get("/api/account").json()["positions"][0]["mark_price"] == "101"
    asyncio.run(t.quote(SOL, Decimal("110")))
    assert t.details_revision > details
    assert t.active[0]["status"] == "PARTIAL_TP"


def test_stream_coalesces_quote_and_control_updates(trader):
    t = trader.app.state.trading
    with trader.websocket_connect("/ws/stream", headers=dict(trader.headers)) as socket:
        assert socket.receive_json()["type"] == "update"
        t.changed(quote=True)
        socket.send_text("poll")
        assert socket.receive_json() == {"type": "quote", "revision": t.revision}
        t.changed()
        t.changed(quote=True)
        socket.send_text("poll")
        assert socket.receive_json() == {"type": "update", "revision": t.revision}


def test_okx_draft_uses_same_slot_without_saving_or_switching(trader, monkeypatch):
    from conftest import SECRET, PASSPHRASE

    t = trader.app.state.trading
    client = SimpleNamespace(check_account_mode=AsyncMock(), account=AsyncMock(return_value=SimpleNamespace(cash=50)),
                             close=AsyncMock())
    calls = []

    def factory(*values, simulated, allow_live):
        calls.append((values, simulated))
        return client

    monkeypatch.setattr(t, "_okx_client_factory", factory)
    endpoint = "/api/integrations/okx/test"
    response = trader.post(endpoint, json=dict(target="demo", api_key="draft-key"))
    assert response.json()["ok"] and "draft-key" not in response.text
    assert trader.post(endpoint, json=dict(target="live", api_key="short")).status_code == 400
    live = dict(target="live", api_key="draft-only", api_secret="secret", passphrase="pass")
    assert trader.post(endpoint, json=live).json()["ok"]
    assert calls == [(("draft-key", SECRET, PASSPHRASE), True), (("draft-only", "secret", "pass"), False)]
    assert client.close.await_count == 2 and t.mode == "paper"
    assert t.store.okx_source("demo") == "env" and t.store.okx_source("live") == "none"
    assert not t.store.path.exists()


def test_multi_round_timeout_budgets_survive_restart(trader, settings, monkeypatch):
    configure(trader, monkeypatch)
    cfg = dict(timeout_seconds=240, reasoning_effort="xhigh", tool_timeout_seconds=25,
               backup=dict(model="reserve", provider="gemini_api", timeout_seconds=100),
               review_mode="strict", voters=[dict(provider="gemini_api", model=name, timeout_seconds=limit)
                                              for name, limit in [("risk", 60), ("counter", 120)]])
    saved = trader.patch("/api/integrations/ai", json=cfg).json()
    assert saved["ai"]["timeout_seconds"] == 240 and saved["tool_timeout_seconds"] == 25
    state = IntegrationStore(settings).state
    assert (state.ai.timeout_seconds, state.backup.timeout_seconds, state.tool_timeout_seconds) == (240, 100, 25)
    service = trader.app.state.ai_trader
    assert service.time_budget()["total"] == 30 + 5*240 + 100 + 4*25 + 2*120
    assert service.time_budget(review=True)["total"] == 30 + 240 + 100 + 2*120
    limits = []
    timeout = asyncio.timeout

    def observe(seconds):
        limits.append(seconds)
        return timeout(seconds)

    monkeypatch.setattr(asyncio, "timeout", observe)
    asyncio.run(service._complete(state.ai, "", "", "主模型"))
    assert 240 in limits and 18 not in limits
    trader.patch("/api/integrations/ai", json={"decision_timeout_seconds": 320})
    assert service.time_budget()["total"] == 320 == IntegrationStore(settings).state.decision_timeout_seconds


@pytest.mark.parametrize("stage", ["主模型", "压测", "评审"])
def test_logs_distinguish_timeouts(trader, monkeypatch, stage):
    configure(trader, monkeypatch)
    engine = trader.app.state.ai_engine
    complete = engine.complete

    async def respond(config, **kwargs):
        if stage == "主模型":
            raise TimeoutError
        if stage == "评审" and config.model == "voter":
            raise TradingError("请求超时", 504)
        return await complete(config, **kwargs)

    async def batch(jobs, **kwargs):
        if "history" in kwargs:
            return [{}]
        raise TimeoutError

    monkeypatch.setattr(engine, "complete", respond)
    if stage == "压测":
        monkeypatch.setattr("backend.plan_simulator.batch", batch)
    result = trader.post("/api/ai/analyze", json={}).json()
    assert result["action"] == "hold" and stage+"超时" in result["summary"]
    assert "秒" in result["summary"] and not trader.app.state.trading.active
    if stage == "评审":
        assert "评审超时" in result["votes"][1]["reason"]


def test_explicit_deadline_names_interrupted_step(trader, monkeypatch):
    configure(trader, monkeypatch)
    trader.patch("/api/integrations/ai", json={"decision_timeout_seconds": 1})

    async def slow(*args, **kwargs):
        await asyncio.sleep(5)

    monkeypatch.setattr(trader.app.state.ai_engine, "complete", slow)
    result = trader.post("/api/ai/analyze", json={}).json()
    assert "整轮决策超时" in result["summary"] and "第 1 轮" in result["summary"]
    assert result["timeout_budget"]["total"] == 1 and result["retryable"]


def test_market_refresh_only_updates_monitor(trader, monkeypatch):
    t = trader.app.state.trading
    raw = intel()
    raw["universe"][1]["calibrated_confidence"] = .98
    raw["macro_countdown"] = {"macro_blackout_active": True}
    raw["black_swan_alerts"] = {"stablecoin_status": {"max_deviation_pct": .3}}
    t.intel_context = lambda: raw
    scan = AsyncMock()
    complete = AsyncMock()
    monkeypatch.setattr(t.runtime.intel, "refresh", scan)
    monkeypatch.setattr(trader.app.state.ai_engine, "complete", complete)
    assert trader.post("/api/ai/market/refresh").json()["fresh"]
    scan.assert_awaited_once()
    complete.assert_not_awaited()
    report = trader.get("/api/ai/monitor").json()
    assert report["market"]["stablecoins"]["max_deviation_pct"] == .3
    assert report["market"]["macro"]["macro_blackout_active"]
    assert report["market"]["ranking"][0]["symbol"] == ETH
    assert report["setup"]["channels"] == [] and not report["models"][0].get("last_success")
    assert trader.get("/api/ai/history").json() == []


def test_notification_filters_and_clear_one_channel(trader, monkeypatch):
    config = "/api/v1/intel/config"
    notice = dict(enabled=True, feishu_webhook_url="https://example.com/one",
                  generic_webhook_url="https://example.com/two", notify_on_open=False,
                  notify_on_approval=True, notify_on_error=False, notify_on_close=False)
    trader.patch(config, json={"notifications":notice})
    updated = trader.patch(config, json={"notifications":{"clear_feishu":True}}).json()["notifications"]
    assert not updated["has_feishu"] and updated["has_generic"]
    setup = trader.get("/api/ai/monitor").json()["setup"]
    assert setup["channels"] == ["generic"] and setup["notifications_enabled"]
    t = trader.app.state.trading
    received = []

    async def receive(http, settings, message):
        received.append(message)

    monkeypatch.setattr("backend.runtime.send_notifications", receive)

    async def deliver():
        from backend.runtime import Runtime
        worker = Runtime(t, t.runtime.intel, t.runtime.trader)
        for event in ("open", "approval", "close", "circuit_breaker", "error"):
            worker.alert(event, event)
        task = asyncio.create_task(worker.notify())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(deliver())
    assert received == ["approval", "circuit_breaker"]


def test_market_only_timeout_has_a_readable_response(trader, monkeypatch):
    t = trader.app.state.trading
    monkeypatch.setattr(t.runtime.intel, "refresh", AsyncMock(side_effect=TimeoutError))
    response = trader.post("/api/ai/market/refresh")
    assert response.status_code == 504 and "行情刷新超时" in response.json()["detail"]
    assert not t.runtime.trader.busy


def test_cloud_timeout_is_visible_after_local_recovery(monkeypatch):
    from backend import plan_simulator

    def timeout(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(plan_simulator, "remote_map", timeout)
    monkeypatch.setattr(plan_simulator, "simulate", lambda job: dict(paths=600))
    result = asyncio.run(plan_simulator.batch([{}], app="example"))
    assert result[0]["engine"] == "local_fallback"
    assert "Modal 压测超时" in result[0]["fallback_reason"]


def test_model_health_does_not_follow_replaced_credentials(trader, monkeypatch):
    configure(trader, monkeypatch)
    mocked = AsyncMock(return_value=dict(ok=True, latency_ms=42))
    monkeypatch.setattr(trader.app.state.ai_engine, "test_connection", mocked)
    assert trader.post("/api/integrations/ai/test").json()["ok"]
    assert trader.get("/api/ai/monitor").json()["models"][0]["last_success"]
    trader.patch("/api/integrations/ai", json={"api_key":"replacement"})
    assert "last_success" not in trader.get("/api/ai/monitor").json()["models"][0]
