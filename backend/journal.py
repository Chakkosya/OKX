import json
from decimal import Decimal as D
from statistics import mean
from time import time

from backend.integrations.store import atomic_write_json


class Journal:
    def __init__(self, path, mode):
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
                    self.save()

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
