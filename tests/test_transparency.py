import asyncio
import csv
import io
import json
import logging
import time
from datetime import datetime
from dataclasses import asdict
from decimal import Decimal as D
from threading import Event

import pytest

from backend.integrations.ai_trader import simulation_for
from backend.integrations.decision_evidence import explain
from backend.plan_engine import emergency
from backend.integrations.store import IntegrationStore
from backend.main import beijing_formatter
from backend.time_display import beijing_time
from backend.plan_simulator import simulate
from backend.risk import Limits, RiskManager, RiskViolation, TradePlan, stress_ok
from conftest import KEY, PASSPHRASE, SECRET
from intel.config import utc_iso
from plan_cases import ETH, FEATURE, SOL, STRESS, intel, plan, rules
from test_integrations_and_ai import configure
from test_plan_engine import arm, quote
from test_plan_risk import preview


@pytest.mark.parametrize("strategy", ["left_rebound", "range_swing"])
def test_neutral_drift_keeps_raw_comparison_and_tail(strategy):
    job = {**plan(), **FEATURE, "returns_4h": ["-.03", ".01", "-.01"] * 14, "holding_hours": 24,
           "tp1": "110", "tp2": "120", "rules": asdict(rules(SOL))}
    raw = simulate(job, paths=100)
    adapted = simulate(dict(job, strategy_type=strategy), paths=100)
    assert adapted["raw_ev_usdt"] == raw["expected_value_usdt"]
    assert D(adapted["expected_value_usdt"]) > D(adapted["raw_ev_usdt"])
    assert adapted["tail_liquidation_prob"] >= raw["tail_liquidation_prob"]
    single = simulate(dict(job, strategy_type=strategy, single_exit_fallback=True), paths=100)
    assert not single["tp1_prob"] and single["funding_events"] > 0


def test_profile_switch_keeps_hard_limits_and_persists(trader, settings):
    assert trader.get("/api/integrations").json()["confidence_threshold"] == .58
    for name, rr, k, major, pct in (("steady", 1.5, 2, 2, .5), ("active", 1.3, 3, 3, 1), ("balanced", 1.4, 2, 3, 1)):
        response = trader.patch("/api/trading-profile", json=dict(profile=name))
        assert response.status_code == 200
        risk, config = response.json()["risk"], response.json()["intel"]
        assert (risk["max_leverage_major"], float(risk["max_risk_pct_equity"])) == (major, pct)
        assert config["ai_fallback_top_k"] == k and config["majors_only"] == (name == "steady")
        assert config["min_confidence_threshold"] == (.52 if name == "active" else .58)
        assert float(risk["min_net_rr"]) == rr and risk["require_positive_ev"] == (name != "active")
        state = IntegrationStore(settings).state
        assert state.trading_profile == name and state.strategy_prompt
        limits = RiskManager(settings).limits
        assert not stress_ok(dict(STRESS, tail_liquidation_prob=.01001), limits)
        assert stress_ok(dict(STRESS, hit_sl_prob=.75, expected_value_usdt=-1), limits) == (name == "active")
    for invalid in (dict(min_net_rr=1.19), dict(max_hit_sl_prob=.81), dict(max_leverage_major=4)):
        assert trader.patch("/api/trading-profile", json=dict(profile="active", limits=invalid)).status_code == 422
    assert trader.get("/api/account").json()["mode"] == "paper"
    assert Limits().min_net_rr == D("1.5")


def test_minimum_contract_shortfall(settings):
    risk = RiskManager(settings)
    risk.limits.max_order_notional_usdt = D("9")
    with pytest.raises(RiskViolation, match="所需保证金.*风险预算缺口"):
        preview(risk, plan())


@pytest.mark.parametrize("third", [False, True])
def test_correct_compare_then_retry_same_instrument(trader, monkeypatch, third):
    configure(trader, monkeypatch)
    ai = trader.app.state.ai_trader
    ai.store.state.voting = False
    args = simulation_for(TradePlan(**plan())).model_dump(mode="json")
    def tool(name, **kwargs):
        return dict(type="tool_call", tool=name, args=kwargs)

    comparison = tool("compare_candidates", symbols=[SOL, ETH])
    simulate_ok = tool("simulate_trade_plan", **args)
    brief = dict(big_picture="大盘企稳", why_this_coin="相对强势", battle_plan="回踩入场",
                 risk_reward_plain="风险不超过本金的 0.5%", lesson_takeaway="等回踩")
    analysis = dict(market_diagnosis="趋势", candidate_comparison={SOL:"领涨", ETH:"偏弱"}, bull_case="放量",
                    bear_case="波动", key_levels="100", tool_verification_summary="通过", plain_brief=brief)
    replies = [tool("optimize_risk_grid", instrument=SOL, direction="long", entry_zone=[99, 100], target_tp=120),
               tool("compare_candidates", symbols=[SOL]), comparison,
               tool("simulate_trade_plan", **dict(args, hard_stop_loss="89")), simulate_ok,
               simulate_ok if third else dict(type="final_decision", action="create_trade_plan",
                                              plan=plan(), summary="入场", analysis=analysis)]

    async def answer(*args, **kwargs):
        return dict(text=json.dumps(replies.pop(0)))
    monkeypatch.setattr(ai.ai_engine, "complete", answer)
    record = trader.post("/api/ai/analyze", json={}).json()
    assert all(step["result"]["correction"] for step in record["tools"][:2])
    first, second = record["tools"][3:5]
    assert any(c["name"] == "扣费净盈亏比" and not c["passed"] and "差距" in c["note"] for c in first["result"]["checks"])
    assert second["result"]["eligible"] and len(record["funnel"]) == 7
    assert len([s for s in record["tools"] if s["tool"] == "simulate_trade_plan"]) == 2
    if third:
        assert "最多两次" in record["diagnostics"]["error_detail"] and record["outcome"] == "downgraded"
        assert not ai.trading.active
    else:
        assert record["outcome"] == "plan_created" and record["analysis"]["plain_brief"] == brief
        assert record["budget_preview"]["instrument"] == SOL


@pytest.mark.parametrize("mode,all_down,passed", [("strict", False, False), ("balanced", False, True),
                                                  ("balanced", True, False)])
def test_review_abstentions(trader, monkeypatch, mode, all_down, passed):
    configure(trader, monkeypatch)
    trader.patch("/api/integrations/ai", json=dict(review_mode=mode, voters=[
        dict(provider="gemini_api", model=name) for name in ("slow", "good")]))
    engine = trader.app.state.ai_engine
    complete = engine.complete
    async def answer(config, **kwargs):
        if config.model == "primary":
            return await complete(config, **kwargs)
        if config.model == "slow" or all_down:
            raise TimeoutError
        return dict(text='{"approve":true,"reason":"通过"}')
    monkeypatch.setattr(engine, "complete", answer)
    record = trader.post("/api/ai/analyze", json={}).json()
    assert record["outcome"] == ("plan_created" if passed else "vote_rejected")
    assert bool(record["votes"][1].get("abstain")) == (mode == "balanced")
    assert ("independent" in record) == (mode == "strict")


def test_diagnostics_archive_export_and_stats(trader, monkeypatch):
    configure(trader, monkeypatch)
    ai = trader.app.state.ai_trader
    secrets = [KEY, SECRET, PASSPHRASE, "primary-key-1234", "second-secret-1234", "upstream-xyz"]
    async def invalid(*args, **kwargs):
        return {"text": "invalid " + " ".join(secrets[:-1]) + " Bearer upstream-xyz " + "x" * 1000}
    monkeypatch.setattr(ai.ai_engine, "complete", invalid)
    record = trader.post("/api/ai/analyze", json={"instruction": KEY}).json()
    assert record["outcome"] == "downgraded"
    assert len(record["diagnostics"]["raw_preview"]) == 600
    assert record["analysis"]["re_evaluate_trigger"]
    ai._audit.extend(dict(record, created_at=utc_iso(time.time() - 172800), audit_id=str(i)) for i in range(299))
    trader.post("/api/ai/analyze", json={})
    assert json.loads(ai.archive_path.read_text("utf8"))["audit_id"] == "298"
    assert len(json.loads(ai.audit_path.read_text("utf8"))) == 300
    stats = trader.get("/api/ai/monitor").json()["decision_stats"]
    assert stats["24h"]["by_outcome"]["downgraded"] == 2
    assert stats["7d"]["block_reasons"]["异常降级"] == 301
    rows = trader.get("/api/ai/logs/export?format=json")
    sheet = trader.get("/api/ai/logs/export?format=csv")
    assert len(rows.json()) == len(list(csv.DictReader(io.StringIO(sheet.text)))) == 301
    for secret in secrets:
        assert secret not in rows.text + sheet.text + ai.audit_path.read_text("utf8") + ai.archive_path.read_text("utf8")


def test_beijing_audit_search_export_and_closed_order(trader):
    ai = trader.app.state.ai_trader
    stamp = "2026-12-12T23:43:51Z"
    close = datetime.fromisoformat("2026-12-13T00:10:00Z").timestamp()
    ai.trading.trades.extend([dict(plan_id="first", closed_at=close), dict(plan_id="last", closed_at=close+1800)])
    ai._audit.extend([
        dict(mode=ai.trading.mode, analysis={}, audit_id="a", proposal_id="first", created_at=stamp,
             completed_at="2026-12-13T07:44:41+08:00", evidence={"timestamp": "2026-12-12T15:43:51Z"}),
        dict(mode=ai.trading.mode, analysis={}, audit_id="b", proposal_id="last", created_at="2026-12-12T14:00:00Z"),
    ])
    logs = trader.get("/api/ai/logs", params={"kind": "closed"}).json()
    assert [r["audit_id"] for r in logs["items"]] == ["b", "a"]
    assert trader.get("/api/ai/logs", params={"q": "2026/12/13 07:43:51"}).json()["total"] == 1
    output = trader.get("/api/ai/logs/export").json()
    assert output[0]["created_at"] == stamp and output[1]["completed_at_beijing"] == ""
    assert beijing_time(output[0]["snapshot_at_beijing"]) == "2026/12/12 23:43:51"
    assert beijing_time(str(int(close * 1000))) == output[0]["closed_at_beijing"]
    csv_text = trader.get("/api/ai/logs/export?format=csv").content.decode("utf-8-sig")
    for row in (output[0], next(csv.DictReader(io.StringIO(csv_text)))):
        assert row["snapshot_at_beijing"] == "2026/12/12 23:43:51"
        assert row["created_at_beijing"] == "2026/12/13 07:43:51"
        assert row["completed_at_beijing"] == "2026/12/13 07:44:41"
        assert row["closed_at_beijing"] == "2026/12/13 08:10:00"


def test_server_log_time_uses_shanghai_for_messages_and_access():
    for access in (False, True):
        args = ("127.0.0.1", "GET", "/api/account", "1.1", 200) if access else ()
        record = logging.LogRecord("uvicorn", logging.INFO, "", 0, "%s %s %s %s %s" if access else "OK", args, None)
        record.created = datetime.fromisoformat("2026-12-12T23:43:51Z").timestamp()
        assert beijing_formatter(access=access).format(record).startswith("2026/12/13 07:43:51 +08:00")


def test_news_policy_refreshes_current_snapshot_and_keeps_other_risk_limits(trader):
    service = trader.app.state.intel_service
    now = service.clock()
    item = dict(id="hylo", source="RSS", published_at=utc_iso(now),
                title="Hylo offers 10% bounty to recover funds after $9.86M Solana exploit")
    snapshot = dict(market_timestamp=now, scanned_at=now, core_market_failed=False, regime={"light": "GREEN"},
                    stablecoin_prices=[1, 1], news=[item], candidates=[dict(symbol=SOL, calibrated_confidence=.9)])
    service.store.write("latest_snapshot", snapshot)
    raw = service.ai_context()
    assert raw["news_blackout_enabled"] and not raw["risk_gate"]["allow_new_entries"] and not emergency(raw)
    trader.patch("/api/trading-profile", json={"news_emergency_exit": True}).raise_for_status()
    assert emergency(trader.app.state.trading.raw)
    saved = trader.patch("/api/trading-profile", json={"news_blackout_enabled": False}).json()["intel"]
    assert not saved["news_blackout_enabled"] and not saved["news_emergency_exit"]
    monitor = trader.get("/api/ai/monitor").json()
    assert not monitor["market"]["news_blackout_enabled"] and monitor["gate"]["allow_new_entries"]
    assert monitor["news_alerts"][0]["title"] == item["title"]
    assert "仅提醒" in explain(service.ai_context())["market_diagnosis"]
    service.store.write("latest_snapshot", dict(snapshot, regime={"light": "RED"}))
    assert not service.ai_context()["risk_gate"]["allow_new_entries"] and emergency(service.ai_context())
    service.store.write("latest_snapshot", snapshot)
    trader.patch("/api/v1/intel/config", json={"news_blackout_enabled": True}).raise_for_status()
    raw = trader.app.state.trading.raw
    assert not raw["risk_gate"]["allow_new_entries"] and not emergency(raw)


def test_notify_only_keeps_pending_entry_and_stop_protection(trader):
    t = trader.app.state.trading
    raw = intel()
    plan = arm(t, raw)
    raw.update(news_blackout_enabled=False, news_emergency_exit=True)
    raw["black_swan_alerts"]["news_alerts"] = [dict(severity="HIGH")]
    assert quote(trader, SOL, 100) and t.exchange.stops
    assert quote(trader, SOL, 101)
    assert not quote(trader, SOL, plan["stop"])
    assert t.trades[0]["exit_reason"] == "hard_stop_loss"


def test_news_does_not_force_exit_and_lesson_fallback(trader):
    t = trader.app.state.trading
    raw = intel()
    arm(t, raw)
    quote(trader, SOL, 100)
    raw["risk_gate"]["allow_new_entries"] = False
    raw["black_swan_alerts"]["news_alerts"] = [dict(severity="HIGH")]
    assert quote(trader, SOL, 101) and t.exchange.stops
    raw["news_emergency_exit"] = True
    assert not quote(trader, SOL, 101)
    row = trader.get("/api/journal").json()["trades"][0]
    assert row["lesson"]["source"] == "rule" and row["lesson"]["verdict"] == "风控及时止损避险"


def test_async_lesson_after_settlement(trader, monkeypatch):
    raw = configure(trader, monkeypatch, auto=True)
    t = trader.app.state.trading
    arm(t, raw)
    quote(trader, SOL, 100)
    started, release = Event(), Event()
    async def lesson(*args, **kwargs):
        started.set()
        await asyncio.to_thread(release.wait, 3)
        return dict(text=json.dumps(dict(verdict="可复制的好交易", why_pnl="达到目标", strategy_takeaway="等确认",
                                         quadrant="good_win", primary_error="none", ev_gap_driver="目标成交",
                                         candidate_hypothesis="验证趋势延续")))
    monkeypatch.setattr(trader.app.state.ai_engine, "complete", lesson)
    assert not quote(trader, SOL, 120)
    assert started.wait(1)
    assert trader.get("/api/journal").json()["trades"][0]["lesson"]["source"] == "rule"
    release.set()
    for _ in range(50):
        row = trader.get("/api/journal").json()["trades"][0]
        if row["lesson"]["source"] == "ai":
            break
        time.sleep(.02)
    assert row["lesson"]["why_pnl"] == "达到目标"


@pytest.mark.parametrize("outcome", ["ai_hold", "no_candidates", "rule_blocked", "stress_rejected"])
def test_hold_classification_and_trigger(trader, monkeypatch, outcome):
    raw = configure(trader, monkeypatch)
    if outcome in ("no_candidates", "rule_blocked"):
        raw.update(top_candidates=[], risk_gate=dict(allow_new_entries=False, halt_reasons=[
            "当前没有达到置信度门槛的标的" if outcome == "no_candidates" else "BTC 大盘红灯"]))
    replies = [dict(type="tool_call", tool="compare_candidates", args=dict(symbols=[SOL, ETH]))]
    if outcome == "stress_rejected":
        args = simulation_for(TradePlan(**plan())).model_dump(mode="json")
        replies.append(dict(type="tool_call", tool="simulate_trade_plan", args=dict(args, hard_stop_loss="89")))
    analysis = dict(market_diagnosis="震荡", candidate_comparison={SOL: "等待企稳"}, bull_case="反弹",
                    bear_case="回落", key_levels="100", tool_verification_summary="观望",
                    re_evaluate_trigger="SOL 收复 100 再看")
    replies.append(dict(type="final_decision", action="hold", summary="等待突破", analysis=analysis))

    async def answer(*args, **kwargs):
        return dict(text=json.dumps(replies.pop(0)))

    monkeypatch.setattr(trader.app.state.ai_engine, "complete", answer)
    record = asyncio.run(trader.app.state.ai_trader.analyze())
    assert record["outcome"] == outcome and len(record["funnel"]) == 7
    if outcome in ("ai_hold", "stress_rejected"):
        assert record["analysis"]["re_evaluate_trigger"] == "SOL 收复 100 再看"
    else:
        assert not record["model_called"] and record["analysis"]["re_evaluate_trigger"]


def test_schema_error_scrubs_upstream_data(trader, monkeypatch):
    configure(trader, monkeypatch)
    async def invalid(*args, **kwargs):
        return dict(text=json.dumps(dict(type="tool_call", tool="simulate_trade_plan",
                                         args=dict(instrument=SOL, api_key="draft-upstream", passphrase="private-draft"))))
    monkeypatch.setattr(trader.app.state.ai_engine, "complete", invalid)
    response = trader.post("/api/ai/analyze", json={})
    assert "draft-upstream" not in response.text and "private-draft" not in response.text
    assert response.json()["diagnostics"]["stage"].endswith("simulate_trade_plan")


def test_occupied_and_exhausted_candidates_end_without_another_model_call(trader, monkeypatch):
    raw = configure(trader, monkeypatch, auto=True)
    service = trader.app.state.ai_trader
    t = service.trading
    algo, zeta = "ALGO-USDT-SWAP", "ZETA-USDT-SWAP"
    for row, symbol in zip(raw["universe"], [algo, zeta]):
        row.update(symbol=symbol, fallback_candidate=True, calibrated_confidence=.43)
        raw["technical"][symbol] = FEATURE
        t.exchange.instrument_rules[symbol] = rules(symbol)
        t.exchange.marks[symbol] = D("100")
    arm(t, raw, symbol=algo)
    comparison = dict(type="tool_call", tool="compare_candidates", args=dict(symbols=[algo, zeta]))
    def simulation(s):
        return dict(type="tool_call", tool="simulate_trade_plan",
                    args=simulation_for(TradePlan(**plan(s))).model_dump(mode="json"))

    replies = [comparison, simulation(algo), simulation(zeta), simulation(zeta)]
    calls, simulations = [], []

    async def answer(config, **kwargs):
        calls.append(kwargs["user_prompt"])
        return dict(text=json.dumps(replies.pop(0)))

    def remote(app, name, jobs):
        if name == "replay_trade_plan_history":
            return [dict(sample_size=9, win_rate=.6)]
        simulations.append(jobs[0]["instrument"])
        return [dict(STRESS, notional_usdt="1000", cvar_99_usdt="50", expected_value_usdt="0")]

    monkeypatch.setattr(service.ai_engine, "complete", answer)
    monkeypatch.setattr("backend.plan_simulator.remote_map", remote)
    record = asyncio.run(service.analyze(auto_execute=True))
    assert len(calls) == 4 and simulations == [zeta, zeta]
    assert record["outcome"] == "stress_rejected" and record["action"] == "hold"
    assert "已有剧本或仓位" in record["summary"] and "净期望" in record["summary"]
    assert "2 次压测" in record["funnel"][4]["note"] and record["watch"]["instrument"] == zeta
    assert zeta in record["analysis"]["re_evaluate_trigger"]
    assert not record.get("downgraded") and len(t.active) == 1
    raw["top_candidates"] = raw["universe"][:1]
    blocked = asyncio.run(service.analyze(auto_execute=True))
    assert blocked["outcome"] == "rule_blocked" and "watch" not in blocked and len(calls) == 4


@pytest.mark.parametrize("repair", ["valid", "invalid", "changed", "hold"])
def test_fifth_round_format_retry_is_stateless_and_preserves_risk_limits(trader, monkeypatch, repair):
    configure(trader, monkeypatch)
    service = trader.app.state.ai_trader
    service.store.state.voting = False
    if repair == "valid":
        trader.patch("/api/integrations/ai", json={"backup": dict(model="backup", provider="gemini_api",
                                                                   api_key="reserve-12345")})
    compare = dict(type="tool_call", tool="compare_candidates", args=dict(symbols=[SOL, ETH]))
    sim = dict(type="tool_call", tool="simulate_trade_plan",
               args=simulation_for(TradePlan(**plan())).model_dump(mode="json"))
    analysis = dict(market_diagnosis="趋势", candidate_comparison={SOL:"领涨", ETH:"偏弱"}, bull_case="放量",
                    bear_case="波动", key_levels="100", tool_verification_summary="通过")
    decision = dict(type="final_decision", action="create_trade_plan", plan=plan(), summary="入场", analysis=analysis)
    malformed = dict(decision, summary="不应重复的主观原文", analysis=dict(analysis, candidate_comparison="缺少按合约分组的对比"))
    if repair == "hold":
        malformed.update(action="hold", plan=None)
    corrected = malformed if repair == "invalid" else decision
    if repair == "changed":
        corrected = dict(decision, plan=dict(plan(), hard_stop_loss="94"))
    replies = [compare, sim, compare, compare, malformed, corrected]
    calls = []

    async def answer(config, **kwargs):
        calls.append((config.model, kwargs["user_prompt"]))
        return dict(text=json.dumps(replies.pop(0)))

    monkeypatch.setattr(service.ai_engine, "complete", answer)
    record = trader.post("/api/ai/analyze", json={}).json()
    assert len(calls) == 6 and record["format_retry"]["turn"] == 5
    prompt = calls[-1][1]
    assert "analysis.candidate_comparison 应为键值对象" in prompt and "不应重复的主观原文" not in prompt
    assert '"tool_call"' not in prompt
    assert [step["turn"] for step in record["tools"] if "turn" in step] == [1, 2, 3, 4]
    assert sum(step["tool"] == "simulate_trade_plan" for step in record["tools"]) == 1
    if repair == "valid":
        assert record["outcome"] == "plan_created" and calls[-1][0] == "backup"
    else:
        assert record["action"] == "hold" and not service.trading.active
        reason = {"invalid":"analysis.candidate_comparison 应为键值对象", "changed":"剧本与压测参数不一致",
                  "hold":"观望格式修正不得改变交易动作"}
        assert reason[repair] in record["summary"]
