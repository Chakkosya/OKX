import asyncio
import json
from decimal import Decimal
from itertools import product
from time import sleep, time
from typing import get_args

import pytest
from pydantic import ValidationError

from backend.integrations.memory_engine import (
    CONFIRM, INDEPENDENT, PREFER, MemoryEngine, Proposal, consolidate_rules, decision_memory,
    counterfactual, feature_tags, new_book, update_patterns, watch_candidate,
)
from backend.journal import Journal, risk_metrics, voter_stats
from backend.risk import Strategy
from intel.config import utc_iso
from intel.data_pipeline import Bar, Observation
from intel.models import STATES
from intel.universe import BTC
from plan_cases import ETH, SOL, intel
from test_integrations_and_ai import configure
from test_plan_engine import arm, quote

BULL = "TREND_BULL"
STRATEGY = "trend_pullback"
SCOPE = dict(regime=BULL, strategy=STRATEGY, category="alt")


def trade(index, r, model="voter"):
    return dict(instrument=SOL, plan_id=str(index), opened=index, closed_at=index+1, regime=BULL,
                strategy_type=STRATEGY, direction="long", fees_usdt="0.5", funding_usdt="0.1",
                exit_reason="hard_stop_loss" if r < 0 else "take_profit_final", max_risk_usdt="10",
                net_pnl_usdt=str(10 * r), stop_reversal=False, stress={"expected_value_usdt": "4"},
                votes=[dict(model=model, approve=True, role="技术分析")])


def case(at, r, scope=SCOPE):
    tags = feature_tags(scope["regime"], scope["strategy"], SOL if scope["category"] == "alt" else ETH, {}, [])
    return dict(id=str(at), kind="executed_trade", decision_at=at, feature_tags=tags, r_multiple=r,
                quadrant="good_win" if r > 0 else "good_loss", primary_error="none", stop_reversal=False,
                candidate_hypothesis="验证趋势", voter_audit=[])


def propose(scope=SCOPE, op="ADD", action=PREFER, condition="同类候选", rid=None):
    return Proposal.model_validate({"scope": scope, "op": op, "if": condition, "then": action, "id": rid})


def wait_case(memory, reversal=False):
    for _ in range(100):
        cases = memory.book("paper")["cases"]
        if cases and cases[0]["stop_reversal"] is reversal:
            return cases[0]
        sleep(.02)
    pytest.fail("归因未完成")


def test_isolated_prompts_and_settled_fields_only(trader, monkeypatch):
    configure(trader, monkeypatch)
    t, service = trader.app.state.trading, trader.app.state.ai_trader
    service._audit.append(dict(mode="paper", summary="历史主观锚点", analysis={"why": "历史主观锚点"}))
    t.trades.extend(dict(trade(i, 1), lesson="历史主观锚点") for i in range(5))
    t.trades.append(dict(trade(6, 1), net_pnl_usdt=None))
    context = asyncio.run(service._build_context())
    assert "历史主观锚点" not in json.dumps(context, ensure_ascii=False)
    assert "recent_decisions" not in context and len(context["recent_trades"]) == 3
    assert set(context["recent_trades"][0]) == {"direction", "exit_reason", "instrument", "net_pnl_usdt",
                                                "strategy_type", "stop_reversal"}
    calls = []
    complete = service.ai_engine.complete

    async def collect(config, **args):
        calls.append(args)
        return await complete(config, **args)

    monkeypatch.setattr(service.ai_engine, "complete", collect)
    record = trader.post("/api/ai/analyze", json={}).json()
    assert record["action"] == "create_trade_plan" and len(calls) == 5
    for args in calls:
        assert args["system_prompt"].startswith(INDEPENDENT)
        assert not {"session_id", "messages", "previous_response_id"} & args.keys()
        prompt = args["user_prompt"]
        assert all(key not in prompt for key in ("历史主观锚点", "工具记录", "compare_candidates", "simulate_trade_plan",
                                                   '"args":', '"tool":', "做多"))
    t.active[0]["events"].append({"detail": "历史主观锚点"})
    assert "历史主观锚点" not in json.dumps(asyncio.run(service._build_context()), ensure_ascii=False)


def test_bounded_matching_and_no_tentative_or_raw_case_text():
    book = new_book()
    for i, strategy in enumerate(get_args(Strategy)):
        scope = dict(SCOPE, strategy=strategy)
        book["cases"] += [case(i*10+j, 1, scope) for j in range(6)]
        consolidate_rules(book, [propose(scope)], 70)
    assert len(book["playbook"]) == 5
    raw = intel()
    raw["top_candidates"] = raw["top_candidates"][:1]
    calibration = dict(realization_ratio=1.3, scenarios=[])
    assert decision_memory(book, calibration, raw)["playbook"] == []
    for rule in book["playbook"]:
        rule["status"] = "active"
    book["cases"].append(case(90, 9, dict(SCOPE, category="major")))
    book["cases"].append(case(91, 9, dict(SCOPE, regime="TREND_BEAR")))
    memory = decision_memory(book, calibration, raw)
    assert 0 < len(memory["playbook"]) <= 6 and len(memory["cases"]) <= 5
    assert len(json.dumps(memory)) <= 1500 and "candidate_hypothesis" not in json.dumps(memory)
    calibration["scenarios"] = [dict(regime=BULL, strategy_type=STRATEGY, category="alt", downweighted=True,
                                      risk_samples=10, **risk_metrics([1, 1, -3]))] * 15
    limited = decision_memory(book, calibration, raw)
    assert len(json.dumps(limited)) <= 1500 and limited["calibration"]["scenarios"] and limited["decision_bias_alert"]
    book["playbook"].clear()
    memory = decision_memory(book, dict(realization_ratio=None, scenarios=[]), raw)
    assert len(memory["cases"]) == 5 and all(c["r_multiple"] == 1 for c in memory["cases"])


@pytest.mark.parametrize("advice", ["取消止损", "放宽止损", "亏损时扛单", "为保胜率见好就收", "降低盈亏比下限",
                                     "提高杠杆", "永远不做 SOL", "等" * 81])
def test_only_safe_general_preferences(advice):
    with pytest.raises(ValidationError):
        propose(action=advice)


def test_block_coin_scopes_and_weak_evidence():
    for scope in [dict(SCOPE, symbol=SOL), dict(SCOPE, category="SOL"), dict(SCOPE, strategy=SOL)]:
        with pytest.raises(ValidationError):
            propose(scope)
    for values in ([1], [1, 1], [1, 1, 1, -4], [2, 2, 2, -.1, -.1, -.1]):
        book = new_book()
        book["cases"] = [case(i, v) for i, v in enumerate(values)]
        consolidate_rules(book, [propose()], 10)
        assert not book["playbook"]
    book["cases"] = [case(1, 1), case(2, 1), dict(case(3, 1), primary_error="external_shock")]
    consolidate_rules(book, [propose()], 11)
    assert not book["playbook"]


def test_independent_validation_reinforcement_and_retirement():
    book = new_book()
    book["cases"] = [case(i, 1) for i in range(3)]
    consolidate_rules(book, [propose()], 3)
    rule, = book["playbook"]
    assert rule["status"] == "tentative" and rule["oos_wins"] == 0
    book["cases"] += [case(4, 1), case(5, 1), case(6, 1)]
    consolidate_rules(book, [propose(op="REINFORCE", rid=rule["id"])], 7)
    assert rule["status"] == "active" and rule["oos_net_r"] == 3
    book["cases"] += [case(8, -.2), case(9, -.2)]
    consolidate_rules(book, [propose()], 10)
    assert rule["status"] == "retired" and not rule["enabled"]
    assert [event["op"] for event in book["consolidation_log"]] == ["RETIRE", "REINFORCE", "ADD"]


def test_revise_requires_narrower_scope_and_conflict_resolution():
    book = new_book()
    book["cases"] = [case(i, 1) for i in range(4)] + [case(i, -.2, dict(SCOPE, category="major")) for i in range(4, 7)]
    wide = dict(SCOPE, category="ANY")
    consolidate_rules(book, [propose(wide)], 8)
    rid = book["playbook"][0]["id"]
    consolidate_rules(book, [propose(op="REVISE", rid=rid)], 9)
    rule, = book["playbook"]
    assert rule["scope"] == SCOPE and rule["id"] == rid and book["consolidation_log"][0]["op"] == "REVISE"
    for i in range(3):
        row = case(i + 7, -.15)
        row["feature_tags"]["funding_state"] = "high"
        book["cases"].append(row)
    consolidate_rules(book, [propose(action=CONFIRM, condition="资金费率偏高")], 10)
    assert len([r for r in book["playbook"] if r["enabled"]]) == 1


def test_cap_by_net_contribution_and_log_limit():
    book = new_book()
    for i, (regime, strategy, group) in enumerate(product(STATES, get_args(Strategy), ("alt", "major"))):
        scope = dict(regime=regime, strategy=strategy, category=group)
        book["cases"].extend(case(i*3+j, i+1, scope) for j in range(3))
        consolidate_rules(book, [propose(scope)], 150+i)
    assert len(book["playbook"]) == 15 and len(book["consolidation_log"]) == 30
    assert min(r["net_ev_per_risk"] for r in book["playbook"]) == 26


def test_cost_and_tail_penalty_in_sizing_and_voting(trader):
    t = trader.app.state.trading
    t.trades.extend(trade(i, r) for i, r in enumerate([.1, .1, .1, .1, -2]))
    t.trades[-1]["stop_reversal"] = True
    view = trader.get("/api/ai/memory").json()
    stats = view["calibration"]
    scene, = stats["scenarios"]
    assert scene["win_rate"] == .8 and scene["net_ev_per_risk"] == -.32
    assert scene["worst_loss_r"] == scene["cvar_99_r"] == scene["max_drawdown_r"] == 2
    assert scene["payoff_ratio"] == .05 and scene["stop_reversal_rate"] == 1
    assert stats["realization_ratio"] == -.8 and scene["fee_funding_drag_pct"] > 0
    assert "小赚大亏" in view["decision_bias_alert"] and t.risk.strategy_factor(STRATEGY, BULL, "alt") == Decimal(".5")
    assert t.risk.strategy_factor(STRATEGY, BULL, "major") == 1
    assert .5 <= stats["voters"]["voter"]["weight"] < 1
    assert voter_stats(t.trades[:4], [])["voter"]["weight"] == 1


def test_weight_can_break_balanced_tie(trader, monkeypatch):
    configure(trader, monkeypatch, approve=False)
    t = trader.app.state.trading
    t.trades.extend(dict(trade(i, -1), instrument=ETH) for i in range(5))
    result = trader.post("/api/ai/analyze", json={}).json()
    assert result["votes"][1]["weight"] == .5 and result["action"] == "create_trade_plan"


def test_delayed_stop_reversal_updates_one_case_and_frozen_risk(trader):
    t = trader.app.state.trading
    service = trader.app.state.ai_trader
    plan = arm(t, intel())
    quote(trader, SOL, 100)
    risk = plan["max_risk_usdt"]
    quote(trader, SOL, 94)
    original = wait_case(service.memory)
    assert original["id"] == plan["plan_id"]
    assert original["r_multiple"] == pytest.approx(original["net_pnl_usdt"] / float(risk))
    quote(trader, SOL, 101)
    updated = wait_case(service.memory, True)
    assert updated["primary_error"] == "tight_stop_hunted"
    book = service.memory.book("paper")
    assert book["new_cases"] == len(book["cases"]) == 1 and book["playbook"] == []
    assert json.loads(service.memory.path.read_text("utf8"))["paper"]["cases"][0] == updated


def test_invalid_primary_uses_backup_then_rules_and_associates_opening(trader, monkeypatch):
    configure(trader, monkeypatch, auto=True)
    result = trader.post("/api/ai/analyze", json={"auto_execute": True}).json()
    assert result["action"] == "create_trade_plan"
    service = trader.app.state.ai_trader
    backup = dict(model="backup", provider="gemini_api", api_key="reserve-12345")
    trader.patch("/api/integrations/ai", json={"backup": backup})
    requests = []

    async def broken(config, **args):
        requests.append((config.model, json.loads(args["user_prompt"])))
        return dict(text="{" if config.model == "primary" else '{"quadrant":"illegal"}')

    monkeypatch.setattr(service.ai_engine, "complete", broken)
    quote(trader, SOL, 100)
    quote(trader, SOL, 120)
    learned = wait_case(service.memory)
    assert learned["source"] == "rule" and learned["quadrant"] == "good_win"
    assert [name for name, _ in requests] == ["primary", "backup"]
    opening = requests[0][1]["opening"]
    assert all(opening[key] for key in ("analysis", "evidence", "votes", "stress", "replay", "events"))
    assert opening["feature_tags"]["strategy_type"] == STRATEGY


def test_automatic_batch_mode_isolation_and_rule_controls(trader):
    service = trader.app.state.ai_trader
    t = trader.app.state.trading
    memory = service.memory
    for i in range(5):
        row = trade(time() - 10 + i, 1)
        t.trades.append(row)
        t.engine.enqueue_lesson(row)
    for _ in range(100):
        book = trader.get("/api/ai/memory").json()
        if book["playbook"]:
            break
        sleep(.02)
    rule, = book["playbook"]
    assert rule["status"] == "tentative" and rule["support_count"] == 5
    assert book["samples"]["executed_trade"] == 5 and book["new_cases"] == 0
    restored = MemoryEngine(service.store, service._complete, service.clean)
    assert len(restored.book("paper")["cases"]) == 5 and restored.book("shadow")["cases"] == []
    assert memory.book("okx_live")["playbook"] == []
    path = "/api/ai/memory/rules/" + rule["id"]
    for enabled in (False, True):
        assert trader.patch(path, json=dict(enabled=enabled)).json() == dict(enabled=enabled)
        assert trader.get("/api/ai/memory").json()["playbook"][0]["enabled"] is enabled
    assert trader.post("/api/ai/memory/consolidate").status_code == 202
    for _ in range(100):
        result = trader.get("/api/ai/memory").json()
        if not result["consolidating"]:
            break
        sleep(.02)
    assert not result["consolidating"] and result["playbook"][0]["oos_wins"] == 0
    assert trader.delete(path).status_code == 204
    assert trader.delete(path).status_code == 404
    assert not trader.get("/api/ai/memory").json()["playbook"]


def test_hold_veto_and_news_multiple_horizons(trader, tmp_path):
    service = trader.app.state.ai_trader
    memory = MemoryEngine(service.store, service._complete, service.clean)
    start = 1700002800
    raw = intel()
    raw["market_news"] = [dict(published_at=utc_iso(start), title="Solana upgrades", driver="project",
                               sentiment="positive", symbols=[SOL])]
    votes = [dict(model="voter", role="风险审查", approve=False)]
    record = dict(action="hold", outcome="ai_hold", audit_id="hold", tools=[], summary="等确认",
                  created_at=utc_iso(start), votes=[])
    hold = watch_candidate(record, raw)
    veto = watch_candidate(dict(record, outcome="vote_rejected", audit_id="veto", votes=votes), raw)

    class Pipeline:
        async def candles(self, symbol, interval, count, *, as_of):
            def bar(hour):
                close = 100 + hour * (.1 if symbol == SOL else .05)
                return Bar(start + (hour-1)*3600, start + hour*3600, 100, close+1, 99, close)
            return [bar(i) for i in range(1, 73)]

        async def funding_history(self, symbol, now):
            return [Observation(start+3600*8, .001)]

    async def run():
        calibration = Journal(tmp_path / "book.json", "paper").calibration()
        await memory.track("paper", [hold, veto], raw["market_news"])
        await memory.track("paper", [hold, veto], raw["market_news"])
        assert len(memory.book("paper")["pending"]) == 3
        for hours in (4, 24, 72):
            await memory.verify("paper", Pipeline(), start + hours*3600, calibration)
            book = memory.book("paper")
            pattern, = book["intel_patterns"]
            result = pattern["horizons"][f"{hours}h"]
            assert result["samples"] == result["hit_rate"] == 1 and result["reversal_rate"] == 0
            assert result["avg_excess_pct"] == pytest.approx(.05 * hours)
            if hours == 4:
                assert not book["cases"]
                continue
            assert book["new_cases"] == len(book["cases"]) == 2 and not book["playbook"]
            assert {c["kind"] for c in book["cases"]} == {"missed_hold", "vetoed_plan"}
            for c in book["cases"]:
                outcome = c["horizons"][f"{hours}h"]
                assert c["quadrant"] == "bad_miss" and outcome["mfe_pct"] > outcome["net_return_pct"]
                assert outcome["mae_pct"] < -1 and 0 < outcome["net_return_pct"] < hours*.1 - .19
            assert voter_stats([], book["cases"])["voter"]["accuracy"] == 0
        assert not book["pending"] and all(len(c["horizons"]) == 2 for c in book["cases"])

    asyncio.run(run())


def test_veto_captures_intended_plan_and_evidence(trader, monkeypatch):
    configure(trader, monkeypatch, approve=False)
    r = trader.post("/api/ai/analyze", json={}).json()
    assert r["outcome"] == "vote_rejected" and r["watch"]["kind"] == "vetoed_plan"
    assert r["watch"]["price"] == 100 and r["watch"]["instrument"] == SOL
    assert r["watch"]["votes"] == r["votes"] and r["watch"]["feature_tags"]["regime"] == BULL
    for _ in range(50):
        if trader.get("/api/ai/memory").json()["pending"] == 1:
            return
        sleep(.02)
    pytest.fail("否决结果未进入待验真队列")


def test_bad_misses_retire_a_wait_rule_and_avoidance_includes_stop_costs():
    book = new_book()
    book["cases"] = [case(i, -1) for i in range(5)]
    consolidate_rules(book, [propose(action=CONFIRM)], 6)
    rule, = book["playbook"]
    book["cases"] += [dict(case(7, .2), quadrant="bad_miss"), case(8, -1), dict(case(9, .4), quadrant="bad_miss")]
    consolidate_rules(book, [], 10)
    assert rule["status"] == "retired" and rule["oos_net_r"] > 0
    record = dict(action="hold", outcome="ai_hold", audit_id="stop", tools=[], summary="等待确认",
                  created_at=utc_iso(0), votes=[])
    watch = watch_candidate(record, intel())
    result = counterfactual(watch, [Bar(0, 3600, 100, 125, 94, 120)], [])
    assert result["quadrant"] == "good_avoid" and result["stopped"]
    assert result["net_return_pct"] < -4 and result["close_return_pct"] > 0


def test_news_reversal_and_pattern_retrieval():
    book = new_book()
    observations = []
    for n in range(5):
        row = dict(id=str(n), driver="project", sentiment="positive", instrument=SOL, horizons={})
        book["pending"][str(n)] = row
        observations.append((row, {"4h": dict(return_pct=1, btc_pct=2, excess_pct=-1)}))
    update_patterns(book, observations)
    pattern, = book["intel_patterns"]
    assert pattern["reliability"] == "contrarian" and pattern["reversal_rate"] == 1 and pattern["hit_rate"] == 0
    calibration = dict(scenarios=[], realization_ratio=None)
    assert not decision_memory(book, calibration, intel())["intel_patterns"]
    market = dict(intel(), market_news=[dict(driver="project", symbols=[SOL])])
    result, = decision_memory(book, calibration, market)["intel_patterns"]
    assert result["excess_pct"] == {"4h": -1} and result["reliability"] == "contrarian"


def test_backup_attribution_and_invalid_batch_never_change_rules_directly(trader, monkeypatch):
    configure(trader, monkeypatch)
    service = trader.app.state.ai_trader
    trader.patch("/api/integrations/ai", json={"backup": dict(model="backup", provider="gemini_api", api_key="reserve-12345")})
    calls = []

    async def reply(config, **args):
        calls.append(config.model)
        assert args["system_prompt"].startswith(INDEPENDENT)
        if config.model == "primary":
            raise OSError()
        if "playbook" in args["user_prompt"]:
            return dict(text='{"operations":[{"op":"ADD","then":"永远禁止 SOL"}]}')
        return dict(text=json.dumps(dict(quadrant="good_win", primary_error="none", ev_gap_driver="按计划止盈",
                                         candidate_hypothesis="检验回踩", verdict="可复制的好交易",
                                         why_pnl="止盈成交", strategy_takeaway="对照回踩条件")))

    monkeypatch.setattr(service.ai_engine, "complete", reply)
    memory = MemoryEngine(service.store, service._complete, service.clean)

    async def run():
        for i in range(3):
            lesson = await memory.attribute("paper", trade(i, 1), {}, {"scenarios": []})
            assert lesson["source"] == "ai" and not memory.book("paper")["playbook"]
        await memory.consolidate("paper", manual=True)
        rule, = memory.book("paper")["playbook"]
        assert rule["status"] == "tentative" and rule["then"] == PREFER

    asyncio.run(run())
    assert calls == ["primary", "backup"] * 4
