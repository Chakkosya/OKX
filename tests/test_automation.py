import asyncio
import json
from time import time

import httpx
import pytest

from backend.integrations.ai_trader import TradePlan, simulation_for
from backend.integrations.store import IntegrationStore
from backend.okx.models import TradingError
from plan_cases import SOL, ETH, plan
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


@pytest.mark.parametrize("endpoint", ["responses", "chat/completions"])
def test_repeated_auto_selection_with_structured_analysis(trader, monkeypatch, endpoint):
    app = trader.app.state
    engine = app.ai_engine
    complete = engine.complete
    raw = configure(trader, monkeypatch, auto=True)
    monkeypatch.setattr(engine, "complete", complete)
    t = app.trading
    t.raw = raw
    t.store.state.ai.base_url = "https://example.org/v1/" + endpoint
    t.store.state.auto_wake = True
    t.store.state.voting = False
    comparison = dict(tool="compare_candidates", args={"symbols": [SOL, ETH]})
    parameters = simulation_for(TradePlan(**plan())).model_dump(mode="json")
    sim = dict(type="tool_call", tool="simulate_trade_plan", args=parameters)
    analysis = dict(market_diagnosis={"BTC": "趋势"}, bull_case=["突破", "放量"], bear_case={"风险": "回撤"},
                    candidate_comparison=[{"symbol": SOL, "reason": ["强势", "放量"]},
                                          {"symbol": ETH, "reason": {"结构": "震荡"}}],
                    key_levels=[98, 100.5], tool_verification_summary={"net_ev": 10},
                    re_evaluate_trigger={"合约": SOL, "条件": "收盘站上100"})
    hold = dict(action="hold", summary="等待确认", analysis=analysis, plan={})
    brief_hold = dict(action="hold", summary="等待确认", plan=None)
    select = dict(action="create_trade_plan", summary="回踩确认", analysis=dict(analysis, re_evaluate_trigger=""),
                  plain_brief=dict(big_picture="趋势", why_this_coin=["强势", "放量"], battle_plan="回踩",
                                   risk_reward_plain="按预算", lesson_takeaway="等确认"),
                  plan={"instrument": SOL, "runaway_price": "108"})
    replies = [comparison, hold, comparison, brief_hold, comparison, sim, select]
    seen = []

    def reply(request):
        body = json.loads(request.content)
        assert request.url.path.endswith(endpoint)
        if endpoint == "responses":
            assert body["store"] is False and "previous_response_id" not in body
            prompt = body["input"]
        else:
            assert [m["role"] for m in body["messages"]] == ["system", "user"]
            prompt = body["messages"][1]["content"]
        seen.append(prompt)
        text = json.dumps(replies.pop(0), ensure_ascii=False)
        if endpoint == "responses":
            return httpx.Response(200, json={"output": [{"type": "message", "content": [
                {"type": "output_text", "text": text}]}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

    monkeypatch.setattr(engine, "_http_client_factory",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(reply), **kw))

    async def run():
        now = time()
        for i, light in enumerate(("GREEN", "YELLOW", "GREEN")):
            raw["global_regime"]["light"] = light
            await t.runtime.wake_once(now + 310*i)
            await t.runtime.wake_once(now + 310*i + 4)
            record = app.ai_trader._audit[0]
            assert record["source"] == "automatic" and not record.get("format_retry")
            assert record["outcome"] == ("ai_hold" if i < 2 else "plan_created"), record.get("summary")
            if i == 1:
                assert record["analysis"]["re_evaluate_trigger"] and not t.active
            else:
                assert record["analysis"]["candidate_comparison"][SOL] == "强势、放量"
                assert record["analysis"]["key_levels"] == "98、100.5"
            assert "retry_at" not in t.engine.state["wake"]

    asyncio.run(run())
    assert len(seen) == 7 and all("等待确认" not in p for p in seen)
    assert len(t.active) == 1 and t.active[0]["instrument"] == SOL
    actual = app.ai_trader._audit[0]["plan"]
    assert simulation_for(TradePlan(**actual)).model_dump(mode="json") == parameters
    assert app.ai_trader._audit[0]["analysis"]["plain_brief"]["why_this_coin"] == "强势、放量"
    assert actual["entry_cancel_rules"]["runaway_price"] == "108"
    assert actual["post_entry_triggers"]["hard_stop_loss"] and actual["tdMode"] == "isolated"


@pytest.mark.parametrize("selection,expected", [
    ({"instrument": SOL, "runaway_price": "99"}, "方向"),
    ({"instrument": ETH, "runaway_price": "108"}, "未压测"),
    ({"instrument": SOL, "runaway_price": "108", "leverage": 3}, "格式"),
])
def test_compact_selection_cannot_override_the_verified_plan(trader, monkeypatch, selection, expected):
    configure(trader, monkeypatch, auto=True)
    service = trader.app.state.ai_trader
    service.store.state.voting = False
    analysis = dict(market_diagnosis="趋势", candidate_comparison={SOL: "强势", ETH: "震荡"},
                    key_levels={"支撑": 98}, bull_case="放量", bear_case="回撤", tool_verification_summary="已测")
    replies = [dict(tool="compare_candidates", args={"symbols": [SOL, ETH]}),
               dict(tool="simulate_trade_plan", args=simulation_for(TradePlan(**plan())).model_dump(mode="json"))]

    async def answer(*args, **kwargs):
        response = replies.pop(0) if replies else dict(action="create_trade_plan", summary="选定", analysis=analysis, plan=selection)
        return {"text": json.dumps(response)}

    monkeypatch.setattr(service.ai_engine, "complete", answer)
    result = asyncio.run(service.analyze(auto_execute=True))
    assert result["action"] == "hold" and expected in result["summary"]
    assert not service.trading.active
