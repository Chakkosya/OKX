import asyncio
from time import time

from backend.integrations.store import IntegrationStore
from backend.okx.models import TradingError
from test_integrations_and_ai import configure


def test_primary_outage_switches_once_and_redacts(trader, settings, monkeypatch):
    configure(trader, monkeypatch)
    backup = dict(model="reserve", provider="gemini_api", api_key="reserve-12345")
    response = trader.patch("/api/integrations/ai", json={"backup": backup})
    assert response.status_code == 200 and backup["api_key"] not in response.text
    store = IntegrationStore(settings)
    assert store.state.backup.api_key == backup["api_key"] and backup["api_key"] not in store.path.read_text("utf8")
    engine = trader.app.state.ai_engine
    complete = engine.complete

    async def run(config, **kwargs):
        if config.model == "primary":
            raise TradingError("HTTP 429", 502)
        return await complete(config, **kwargs)

    monkeypatch.setattr(engine, "complete", run)
    result = trader.post("/api/ai/analyze", json={}).json()
    assert "HTTP 429" in result["failover_reason"]
    assert result["failover"] and result["model"] == "reserve" and result["votes"][0]["model"] == "reserve"
    models = trader.get("/api/ai/monitor").json()["models"]
    assert models[0]["failures"] == 1 and models[1]["last_success"]
    assert trader.patch("/api/integrations/ai", json={"clear_backup": True}).json()["backup"] is None


def test_auto_retries_technical_failure_only(trader, monkeypatch):
    raw = configure(trader, monkeypatch, auto=True)
    t = trader.app.state.trading
    t.raw = raw
    t.store.state.auto_wake = True
    engine = trader.app.state.ai_engine
    complete = engine.complete

    async def down(*args, **kwargs):
        raise TradingError("HTTP 429", 502)

    async def run():
        now = time()
        monkeypatch.setattr(engine, "complete", down)
        await t.runtime.wake_once(now)
        await t.runtime.wake_once(now + 4)
        wake = t.engine.state["wake"]
        assert wake["retry_at"] == now + 19 and not t.active
        await t.runtime.wake_once(now + 10)
        assert wake["retries"] == 1
        monkeypatch.setattr(engine, "complete", complete)
        await t.runtime.wake_once(now + 20)
        assert t.active and "retry_at" not in wake and not wake["pending"]
    asyncio.run(run())


def test_strict_independent_then_veto(trader, monkeypatch):
    import json
    configure(trader, monkeypatch)
    trader.patch("/api/integrations/ai", json={"review_mode": "strict", "voters": [
        {"provider": "gemini_api", "model": role} for role in ("risk", "counter")]})
    engine = trader.app.state.ai_engine
    complete = engine.complete
    prompts = []

    async def answer(c, **kwargs):
        if c.model == "primary":
            return await complete(c, **kwargs)
        prompt = kwargs["user_prompt"]
        prompts.append(prompt)
        return dict(text=json.dumps(dict(approve=c.model != "risk", reason="risk opinion")))

    monkeypatch.setattr(engine, "complete", answer)
    r = trader.post("/api/ai/analyze", json={}).json()
    assert r["action"] == "hold" and "风险否决" in r["summary"]
    assert len(prompts) == 4 and all("做多" not in p for p in prompts[:2])
    assert "risk opinion" in prompts[2] and not trader.app.state.trading.active


def test_review_cannot_widen_and_tightens_after_funding_spike(trader, monkeypatch):
    from test_plan_engine import arm, quote
    from plan_cases import SOL
    from backend.integrations.ai_trader import Adjustment
    import pytest
    raw = configure(trader, monkeypatch, auto=True)
    t = trader.app.state.trading
    p = arm(t, raw)
    quote(trader, SOL, 100)
    with pytest.raises(TradingError):
        asyncio.run(t.engine.adjust(p, Adjustment(action="tighten", stop="94", reason="test")))
    raw["technical"][SOL] = {**raw["technical"][SOL], "funding_rate_pct": ".08"}
    t.store.state.auto_wake = True
    t.store.state.voting = False

    async def complete(*args, **kwargs):
        return {"text": '{"action":"tighten","stop":"98","reason":"risk"}'}

    monkeypatch.setattr(trader.app.state.ai_engine, "complete", complete)
    asyncio.run(t.runtime.wake_once(time()))
    assert p["stop"] == "98" and p["review_event"] == "资金费率异动"
    record = trader.get("/api/ai/history").json()[0]
    assert record["outcome"] == "review_adjusted"
    assert record["review_context"]["funding_delta_pct"] == "0.07"
    assert record["review_context"]["entry_price"] == "100"
    assert len(t.exchange.stops) == 1


def test_shadow_counts_only_fresh_consecutive_observations(trader):
    t = trader.app.state.trading
    for ts, fresh in [(1000, True), (1030, True), (2000, True), (2030, False), (2060, True), (2090, True)]:
        t.runtime.observe_shadow(ts, fresh)
    report = trader.get("/api/ai/monitor").json()["shadow_run"]
    assert report["seconds"] == 60 and report["continuous"] == 30 and report["interruptions"] == 2


def test_monitor_separates_filtering_from_feed_failure_and_uses_absolute_move(trader, monkeypatch):
    from plan_cases import SOL
    t = trader.app.state.trading
    raw = configure(trader, monkeypatch)
    raw["technical"][SOL] = {**raw["technical"][SOL], "change_24h_pct": 2, "relative_day_pct": -1,
                             "oi_change_24h_pct": -4}
    ctx = asyncio.run(t.runtime.trader._build_context())
    assert ctx["intel_snapshot"]["technical"][SOL]["oi_divergence"]
    raw["top_candidates"] = []
    for row in raw["universe"]:
        row.update(selected=False, filter_note_zh="置信度未达到门槛")
    t.raw = raw
    report = trader.get("/api/ai/monitor").json()
    assert report["filtered"] == {"置信度未达到门槛": 2} and not report["degraded"]
