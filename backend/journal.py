import json
from decimal import Decimal as D
from collections import defaultdict
from math import ceil
from statistics import mean
from time import time

from backend.integrations.store import atomic_write_json
from intel.universe import MAJORS


VERDICTS = ("可复制的好交易", "计划内正常止损", "风控及时止损避险", "扫损后反转需关注止损宽度", "运气成分偏大")


def rule_lesson(row):
    net, reason = D(row["net_pnl_usdt"]), row["exit_reason"]
    if row.get("stop_reversal"):
        index, takeaway = 3, "止损后四小时内价格回到有利一侧。下次对照 4H 波幅与结构支撑，调整距离时同步缩减仓位。"
    elif reason in ("intel_risk_exit", "stop_and_close", "time_stop", "breakeven"):
        index, takeaway = 2, "退出限制了后续敞口。按相同市场阶段回看保护动作是否及时。"
    elif net <= 0:
        index, takeaway = 1, "把实际亏损与开仓时的风险预算对照，检查失效位和成交成本。"
    elif reason in ("take_profit_final", "trailing_stop") and D(row.get("stress", {}).get("expected_value_usdt", 0)) > 0:
        index, takeaway = 0, "记录入场时的大周期方向和回踩位置，在相似行情里验证这套退出规则。"
    else:
        index, takeaway = 4, "一次盈利难以验证优势，比较同类行情下多笔交易的扣费结果。"
    exits = {"take_profit_final": "到达最终止盈位", "trailing_stop": "移动止盈触发", "hard_stop_loss": "触及止损",
             "intel_risk_exit": "市场风险触发退出", "breakeven": "保本保护触发", "time_stop": "持有时间到期",
             "liquidation": "触发强平", "manual_exit": "手动平仓", "stop_and_close": "停机全平"}
    return dict(verdict=VERDICTS[index], source="rule", strategy_takeaway=takeaway,
                why_pnl=f"{row['instrument']} {'做多' if row['direction'] == 'long' else '做空'}，"
                        f"{exits.get(reason, '仓位已关闭')}。计入手续费 {row.get('fees_usdt', 0)} 和资金费 "
                        f"{row.get('funding_usdt', 0)} 后，净损益 {net:+.4f} USDT。")


def category(symbol):
    return "major" if symbol in MAJORS else "alt"


def risk_return(row):
    risk = float(row.get("max_risk_usdt") or 0)
    if risk > 0 and row.get("net_pnl_usdt") is not None:
        return float(row["net_pnl_usdt"]) / risk


def risk_metrics(values):
    if not values:
        return {}
    wins = [r for r in values if r > 0]
    losses = [-r for r in values if r < 0]
    equity = high = drawdown = 0
    for value in values:
        equity += value
        high = max(high, equity)
        drawdown = max(drawdown, high - equity)
    return dict(net_ev_per_risk=round(mean(values), 6),
                payoff_ratio=round(mean(wins) / mean(losses), 4) if wins and losses else None,
                worst_loss_r=round(max(losses, default=0), 4), max_drawdown_r=round(drawdown, 4),
                cvar_99_r=round(max(0, -mean(sorted(values)[:ceil(len(values) / 100)])), 4),
                win_rate=round(len(wins) / len(values), 4))


def underperforming(values):
    if len(values) < 3:
        return False
    metrics = risk_metrics(values)
    return (metrics["net_ev_per_risk"] < 0 or metrics["worst_loss_r"] > 1.5 or
            metrics["win_rate"] >= .6 and metrics["payoff_ratio"] is not None and metrics["payoff_ratio"] < 1)


def voter_stats(trades, cases):
    votes = defaultdict(list)
    for row in trades:  # Use the decision timestamp for drawdowns across trades and vetoes.
        r = risk_return(row)
        if r is not None:
            for vote in row.get("votes", []):
                if vote.get("role") != "主模型" and not vote.get("unavailable") and not vote.get("abstain"):
                    votes[vote["model"]].append((row.get("opened", 0), r if vote["approve"] else -r))
    for case in cases:
        if case["kind"] != "vetoed_plan":
            continue
        sample = case.get("horizons", {}).get("24h")
        if sample:
            for v in case["voter_audit"]:
                votes[v["model"]].append((case["decision_at"], sample["r_multiple"] * (1 if v["approve"] else -1)))
    result = {}
    for name, samples in votes.items():
        signed = [r for _, r in sorted(samples)]
        metrics = risk_metrics(signed)
        weight = 1
        if len(signed) >= 5:
            # A correct veto earns avoided R. A missed winner costs the same R.
            edge = metrics["net_ev_per_risk"]
            if edge > 0:
                edge /= max(1, metrics["cvar_99_r"], metrics["max_drawdown_r"])
            if metrics["worst_loss_r"] > 1.5:
                edge = min(edge, 0)
            weight = round(max(.5, min(1.5, 1 + edge)), 4)
        result[name] = dict(samples=len(signed), accuracy=metrics["win_rate"], weight=weight, **metrics)
    return result


class Journal:
    def __init__(self, path, mode, on_settled=None):
        self.on_settled = on_settled
        self.path = path
        self.data = json.loads(path.read_text("utf8")) if path.exists() else {}
        self.book = self.data.setdefault(mode, dict(trades=[], curve=[]))
        self.trades = self.book["trades"]

    def save(self):
        atomic_write_json(self.path, self.data)

    def observe(self, equity, force=False):
        now = time()
        curve = self.book["curve"]
        if not curve or force or now - curve[-1]["timestamp"] >= 300:
            curve.append({"timestamp": now, "equity": str(equity)})
            self.save()

    def reversal(self, symbol, price):
        now = time()
        for row in reversed(self.trades):
            if row["closed_at"] < now - 4 * 3600:
                break
            if row["instrument"] == symbol and row["exit_reason"] == "hard_stop_loss" and not row["stop_reversal"]:
                if (price - D(row["entry_price"])) * (1 if row["direction"] == "long" else -1) > 0:
                    row["stop_reversal"] = True
                    if row.get("net_pnl_usdt") is not None:
                        row["lesson"] = rule_lesson(row)
                        if self.on_settled:
                            self.on_settled(row)
                    self.save()

    def calibration(self, cases=(), mode=None):
        trades = self.data.get(mode, {}).get("trades", []) if mode else self.trades
        settled = [row for row in trades if row.get("net_pnl_usdt") is not None]
        forecast = sum(float(row.get("stress", {}).get("expected_value_usdt") or 0) for row in settled)
        realized = sum(float(row["net_pnl_usdt"]) for row in settled)
        groups = defaultdict(list)
        for row in settled:
            groups[row["regime"], row["strategy_type"], category(row["instrument"])].append(row)
        scenes = []
        for (regime, strategy, group), rows in groups.items():
            rows = rows[-30:]
            values = [r for row in rows if (r := risk_return(row)) is not None]
            costs = [float(x.get("fees_usdt", 0)) + float(x.get("funding_usdt", 0)) for x in rows]
            gross = sum(abs(float(row["net_pnl_usdt"]) + cost) for row, cost in zip(rows, costs))
            stops = [x for x in rows if x["exit_reason"] == "hard_stop_loss"]
            scenes.append(dict(regime=regime, strategy_type=strategy, category=group, count=len(rows),
                               risk_samples=len(values), **risk_metrics(values),
                               fee_funding_drag_pct=round(100 * sum(costs) / gross, 3) if gross else None,
                               stop_reversal_rate=round(sum(bool(x.get("stop_reversal")) for x in stops) / len(stops), 4)
                               if stops else None, downweighted=underperforming(values)))
        return dict(settled=len(settled), realized_usdt=round(realized, 6), forecast_usdt=round(forecast, 6),
                    realization_ratio=round(realized / forecast, 4) if forecast else None,
                    scenarios=scenes, voters=voter_stats(settled, cases))

    def attribution(self, risk):
        groups, models = {}, {}
        for row in self.trades:
            if row.get("net_pnl_usdt") is None:
                continue
            pnl = D(row["net_pnl_usdt"])
            for field in ("strategy_type", "instrument", "exit_reason"):
                name = row[field] + (" / " + row["regime"] if field == "strategy_type" else "")
                group = groups.setdefault((field, name), dict(kind=field, name=name, count=0, wins=0, reversals=0,
                                                               net=D(0), fees=D(0), funding=D(0), forecast=D(0)))
                group["count"] += 1
                group["wins"] += int(pnl > 0)
                group["reversals"] += int(bool(row.get("stop_reversal")))
                group["net"] += pnl
                group["fees"] += D(row["fees_usdt"])
                group["funding"] += D(row["funding_usdt"])
                group["forecast"] += D(row["stress"]["expected_value_usdt"])
                if field == "strategy_type":
                    group["factor"] = str(risk.strategy_factor(row[field], row["regime"]))
            for vote in row.get("votes", []):
                if vote.get("unavailable") or not pnl:
                    continue
                entry = models.setdefault(vote["model"], dict(name=vote["model"], count=0, correct=0))
                entry["count"] += 1
                entry["correct"] += int(vote["approve"] == (pnl > 0))
        return dict(groups=[{k: str(v) if isinstance(v, D) else v for k, v in g.items()} for g in groups.values()],
                    models=list(models.values()))

    def view(self, account, risk):
        equity = account.equity
        curve = [*self.book["curve"], {"timestamp": time(), "equity": str(equity)}]
        initial = peak = D(curve[0]["equity"])
        dd = D(0)
        for point in curve:
            value = D(point["equity"])
            peak = max(peak, value)
            if peak:
                dd = max(dd, (peak - value) / peak * 100)
        realized = [D(row["net_pnl_usdt"]) for row in self.trades if row.get("net_pnl_usdt") is not None]
        wins, losses = [x for x in realized if x > 0], [-x for x in realized if x < 0]
        return dict(attribution=self.attribution(risk), curve=curve[::max(1, len(curve) // 500)] + [curve[-1]], trades=self.trades[-50:][::-1],
                    total_pnl_usdt=str(equity - initial), total_pct=str((equity / initial - 1) * 100) if initial else None,
                    daily_pnl_usdt=str(risk.daily_pnl),
                    daily_pct=str(risk.daily_pnl * 100 / risk.opening_equity) if risk.opening_equity else None,
                    win_rate=len(wins) / len(realized) if realized else None,
                    payoff_ratio=str(mean(wins) / mean(losses)) if wins and losses else None,
                    max_drawdown_pct=str(dd))
