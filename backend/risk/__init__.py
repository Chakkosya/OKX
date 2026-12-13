import json
from datetime import datetime, timezone
from decimal import Decimal as D
from time import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.integrations.store import atomic_write_json
from backend.okx.models import Account, Direction, InstrumentRules, Money, TradingError, ZERO, liquidation
from backend.journal import category, risk_return, underperforming
from intel.universe import BTC, MAJORS, whitelist

Strategy = Literal["relative_strength_breakout", "left_rebound", "right_confirmation", "trend_pullback", "range_swing"]


class RiskViolation(TradingError):
    pass


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_order_notional_usdt: Money = D(2500)
    max_total_exposure_usdt: Money = D(10000)
    max_daily_loss_usdt: Money = D(500)
    max_daily_loss_pct: D = Field(D(4), gt=0, le=100)
    max_drawdown_7d_pct: D = Field(D(8), gt=0, le=100)
    max_leverage_major: int = Field(3, ge=1, le=3)
    max_leverage_alt: int = Field(2, ge=1, le=2)
    max_concurrent_plans: int = Field(2, ge=1, le=3)
    max_risk_pct_equity: D = Field(D(1), gt=0, le=4)
    max_portfolio_risk_pct: D = Field(D(4), gt=0, le=10)
    max_alt_risk_pct: D = Field(D(3), gt=0, le=10)
    max_correlation: D = Field(D(".85"), gt=0, le=1)
    max_entry_slippage_bps: D = Field(D(20), gt=0, le=200)
    profit_lock_trigger_pct: D = Field(D(0), ge=0, le=100)
    profit_giveback_pct: D = Field(D(50), gt=0, le=100)
    min_net_rr: D = Field(D("1.5"), ge=D("1.2"), le=5)
    max_hit_sl_prob: D = Field(D(".70"), ge=D(".30"), le=D(".80"))
    require_positive_ev: bool = True
    cooldown_minutes: int = Field(60, ge=1, le=10080)


class RiskPatch(Limits):
    kill_switch: bool | None = None


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Entry(Strict):
    type: Literal["limit", "stop_limit"]
    price: Money
    weight: Money
    trigger_price: Money | None = None

    @model_validator(mode="after")
    def trigger(self):
        if (self.type == "stop_limit") != (self.trigger_price is not None):
            raise ValueError("确认单必须指定触发价")
        return self


class Cancellation(Strict):
    ttl_hours: int = Field(ge=1, le=72)
    runaway_price: Money
    red_light: Literal[True]
    macro_blackout: Literal[True]


class Triggers(Strict):
    hard_stop_loss: Literal[True]
    take_profit_partial: Money
    partial_fraction: D = Field(gt=0, lt=1)
    move_sl_to_breakeven: bool
    take_profit_final: Money
    trailing_pct: D | None = Field(None, gt=0, lt=100)
    trailing_atr_mult: Money | None = None
    intel_risk_exit: Literal[True]
    time_stop: int = Field(ge=1, le=168)


class TradePlan(Strict):
    instrument: str
    strategy_type: Strategy
    direction: Direction
    leverage: int = Field(ge=1, le=3)
    tdMode: Literal["isolated"] = "isolated"
    max_risk_pct_equity: Money
    entries: list[Entry] = Field(min_length=1, max_length=5)
    hard_stop_loss: Money
    entry_cancel_rules: Cancellation
    post_entry_triggers: Triggers


def check(checks, name, actual, limit, operator, *, required=True):
    actual, limit = D(str(actual)), D(str(limit))
    passed = not required or {"≤": actual <= limit, "≥": actual >= limit, ">": actual > limit, "<": actual < limit}[operator]
    note = f"要求 {operator} {limit}" if required else "仅供参考，当前画像不要求正期望"
    if not passed:
        note += f"，差距 {abs(actual - limit):.6g}" if actual != limit else "，不能等于边界"
    if checks is not None:
        checks.append(dict(name=name, actual=str(actual), limit=str(limit), passed=passed, note=note))
    return passed


def stress_ok(stats, limits=None, checks=None):
    limits = limits or Limits()
    return all((
        check(checks, "强平尾险", stats["tail_liquidation_prob"], ".01", "≤"),
        check(checks, "扫损概率", stats["hit_sl_prob"], limits.max_hit_sl_prob, "≤"),
        check(checks, "净期望 USDT", stats["expected_value_usdt"], 0, ">", required=limits.require_positive_ev),
    ))


def leverage_cap(symbol, light, atr_pct, limits):
    cap = limits.max_leverage_major if symbol in MAJORS else limits.max_leverage_alt
    return max(1, cap - int(light == "YELLOW") - int(atr_pct >= 4))


def correlation(a, b):
    if not a.get("bar_time") or a["bar_time"] != b.get("bar_time"):
        return None
    x, y = ([D(str(v)) for v in r.get("returns_4h", [])] for r in (a, b))
    if min(len(x), len(y)) < 30:
        return None
    n = min(len(x), len(y))
    x, y = x[-n:], y[-n:]
    mx, my = sum(x) / n, sum(y) / n
    den = (sum((v - mx)**2 for v in x) * sum((v - my)**2 for v in y)).sqrt()
    return sum((u - mx) * (v - my) for u, v in zip(x, y)) / den if den else None


def portfolio(active, technical):
    beta_value = alt_risk = D(0)
    pairs = []
    for i, row in enumerate(active):
        symbol = row["instrument"]
        budget = row["budget_preview"]
        sign = 1 if row.get("direction", budget["direction"]) == "long" else -1
        feature = technical.get(symbol, {})
        btc = technical.get(BTC, {})
        corr = correlation(feature, btc)
        beta = D(1)
        if corr is not None:
            from statistics import pstdev
            beta = corr * pstdev(list(map(D, feature["returns_4h"]))) / pstdev(list(map(D, btc["returns_4h"])))
        beta_value += sign * beta * D(budget["notional_usdt"])
        if symbol not in MAJORS:
            alt_risk += D(budget["max_loss_usdt"])
        for other in active[:i]:
            other_s = other["instrument"]
            co = correlation(feature, technical.get(other_s, {}))
            if co is not None:
                same = other.get("direction", other["budget_preview"]["direction"]) == ("long" if sign == 1 else "short")
                pairs.append(dict(a=symbol, b=other_s, correlation=str(co), exposure_correlation=str(co if same else -co)))
    # Aligned portfolio shocks preserve observed cross-asset co-movement.
    joint = []
    series = [technical.get(r["instrument"], {}) for r in active]
    if (series and series[0].get("bar_time") and all(row.get("bar_time") == series[0]["bar_time"]
            and len(row.get("returns_4h", [])) == 42 for row in series)):
        for returns in zip(*(row["returns_4h"] for row in series)):
            pnl = sum(D(str(move)) * D(r["budget_preview"]["notional_usdt"]) *
                      (1 if r["budget_preview"]["direction"] == "long" else -1)
                      for r, move in zip(active, returns))
            joint.append(pnl)
    gross = sum(D(row["budget_preview"]["notional_usdt"]) for row in active)
    return dict(worst_joint_4h=str(min(joint)) if joint else None, joint_samples=len(joint),
                crash_20_pct=str(-abs(beta_value) / 5 - gross * D(".005")),
                beta_notional=str(beta_value), alt_risk_usdt=str(alt_risk), pairs=pairs,
                btc_down_10=str(-beta_value / 10), btc_up_10=str(beta_value / 10))


def validate_and_size_trade_plan(plan: TradePlan, *, rules: InstrumentRules, account: Account, context: dict,
                                 active: list, stress: dict, risk, feature: dict, checks=None):
    if not stress_ok(stress, risk.limits, checks):
        raise RiskViolation("压力测试未通过，尾险、期望收益或扫损率超限")
    preview = size_trade_plan(plan, rules=rules, account=account, context=context, active=active,
                              risk=risk, feature=feature, checks=checks)
    if "single_exit_fallback" in stress and stress["single_exit_fallback"] != preview["single_exit_fallback"]:
        raise RiskViolation("仓位分批条件已变化，请按实际退出方式重新压测")
    return preview


def size_trade_plan(plan: TradePlan, *, rules: InstrumentRules, account: Account, context: dict,
                    active: list, risk, feature: dict, checks=None):
    risk.ensure_running()
    limits = risk.limits
    symbol = plan.instrument
    if symbol not in whitelist(context) or symbol not in {row["symbol"] for row in context.get("top_candidates", [])}:
        raise RiskViolation("标的不在高流动性精选池")
    gate = context.get("risk_gate", {})
    light = context["global_regime"]["light"]
    if not gate.get("allow_new_entries") or not context.get("data_freshness_ok") or light == "RED":
        raise RiskViolation("市场情报暂停入场")
    symbols = {row["instrument"] for row in active}
    if symbol in symbols or symbol in account.positions:
        raise RiskViolation("同币种已有剧本或仓位")
    if account.positions.keys() - symbols:
        raise RiskViolation("存在未纳入组合预算的仓位")
    if len(symbols) >= limits.max_concurrent_plans:
        raise RiskViolation("并发计划已达上限")
    if feature.get("atr_pct_4h") is None or feature.get("funding_rate_pct") is None or not feature.get("funding_interval_hours"):
        raise RiskViolation("缺少波动率或资金费率")
    cap = leverage_cap(symbol, light, D(str(feature["atr_pct_4h"])), limits)
    if plan.strategy_type == "left_rebound":
        cap = 1
    if not check(checks, "杠杆倍数", plan.leverage, cap, "≤"):
        raise RiskViolation(f"杠杆超限，当前最高 {cap} 倍，左侧反弹限 1 倍")
    if not check(checks, "单笔风险 %", plan.max_risk_pct_equity, limits.max_risk_pct_equity, "≤"):
        raise RiskViolation("单笔风险超限")
    factor = min(D(1), D(str(gate.get("suggested_exposure_multiplier", 1))))
    budget = account.equity * plan.max_risk_pct_equity / 100
    reduced = risk.loss_streak >= 2 or plan.strategy_type == "left_rebound" or risk.profit_locked
    factor *= risk.strategy_factor(plan.strategy_type, context["global_regime"].get("state"), category(symbol))
    t = plan.post_entry_triggers
    sl, tp1, tp2 = plan.hard_stop_loss, t.take_profit_partial, t.take_profit_final
    sign = 1 if plan.direction == "long" else -1
    rate = max(ZERO, sign * D(str(feature["funding_rate_pct"])) / 100)
    funding = rate * (D(t.time_stop) / D(str(feature["funding_interval_hours"]))).to_integral_value(rounding="ROUND_CEILING")
    runaway = plan.entry_cancel_rules.runaway_price
    if any(x % rules.tick for x in (sl, tp1, tp2, runaway)):
        raise RiskViolation("止盈止损与撤单价格必须符合 tickSz")
    total = sum(e.weight for e in plan.entries)
    loss = reward = notional = contracts = ZERO
    entries = []
    legs = []
    single = False
    for entry in plan.entries:
        px = entry.price
        if px % rules.tick or (entry.trigger_price and (entry.trigger_price % rules.tick or
                                                       sign * (px - entry.trigger_price) < 0)):
            raise RiskViolation("入场价格或确认价无效")
        if min(sign * (px - sl), sign * (tp1 - px), sign * (tp2 - tp1), sign * (runaway - px)) <= 0:
            raise RiskViolation("止损、止盈或撤单方向错误")
        liq = liquidation(px, plan.direction, plan.leverage)
        buffer = D(".3") if symbol in MAJORS else D(".4")
        if not check(checks, "强平缓冲", sign * (sl - liq) / abs(px - liq), buffer, "≥"):
            raise RiskViolation("强平安全缓冲不足")
        cost = px * funding + rules.taker_fee * px
        risk_per_base = abs(px - sl) + cost + sl * rules.taker_fee
        allocated = budget * entry.weight / total * factor / (2 if reduced else 1)
        qty = rules.contracts(min(allocated / risk_per_base, limits.max_order_notional_usdt / px * factor / (2 if reduced else 1)))
        if not check(checks, "最小下单张数", qty, rules.minimum_size, "≥"):
            minimum = rules.base(rules.minimum_size)
            gap = max(ZERO, minimum * risk_per_base - allocated)
            raise RiskViolation(f"张数不足，最少 {rules.minimum_size} 张，所需保证金 {minimum * px / plan.leverage:.6g} USDT，"
                                f"风险预算缺口 {gap:.6g} USDT，最小名义金额 {minimum * px:.6g} USDT")
        legs.append((entry, qty, cost, risk_per_base))
        single |= qty < 2 * rules.minimum_size
    for entry, qty, cost, risk_per_base in legs:
        px = entry.price
        if single:
            exit_px = tp2
        else:
            step = rules.lot * t.partial_fraction.as_integer_ratio()[1]
            split = qty // step * step
            if min(split * t.partial_fraction, split * (1 - t.partial_fraction)) < rules.minimum_size:
                raise RiskViolation("分批比例不足以满足最小张数，请调整止盈比例")
            qty = split
            exit_px = t.partial_fraction * tp1 + (1 - t.partial_fraction) * tp2
        profit = sign * (exit_px - px) - cost - exit_px * rules.taker_fee
        if not check(checks, "扣费净盈亏比", profit / risk_per_base, limits.min_net_rr, "≥"):
            raise RiskViolation(f"扣费净盈亏比 {profit / risk_per_base:.3f} 低于 {limits.min_net_rr}")
        base = rules.base(qty)
        contracts += qty
        notional += base * px
        loss += base * risk_per_base
        reward += base * profit
        entries.append({**entry.model_dump(mode="json"), "contracts": str(qty), "base_size": str(base)})
    previous = [row["budget_preview"] for row in active]
    combined_loss = loss + sum(D(p["max_loss_usdt"]) for p in previous)
    if not check(checks, "组合风险 USDT", combined_loss, account.equity * limits.max_portfolio_risk_pct / 100, "≤"):
        raise RiskViolation("组合总风险超限")
    gross = notional + sum(D(p["notional_usdt"]) for p in previous)
    if not check(checks, "总敞口 USDT", gross, limits.max_total_exposure_usdt, "≤"):
        raise RiskViolation("总敞口超限")
    margin = notional / plan.leverage
    reserved = sum(max(ZERO, D(row["budget_preview"]["margin_usdt"]) -
                       (account.positions[row["instrument"]].margin_usdt if row["instrument"] in account.positions else ZERO))
                   for row in active)
    needed = margin + notional * rules.taker_fee + reserved
    if not check(checks, "保证金及手续费 USDT", needed, account.cash, "≤"):
        raise RiskViolation(f"可用保证金不足，需 {needed:.6g} USDT，缺口 {needed - account.cash:.6g} USDT")
    avg = notional / rules.base(contracts)
    preview = {"instrument": symbol, "direction": plan.direction, "leverage": plan.leverage, "entries": entries,
            "contracts": str(contracts), "base_size": str(rules.base(contracts)), "entry_price": str(avg),
            "margin_usdt": str(margin), "max_loss_usdt": str(loss), "net_rr": str(reward / loss), "taker_fee": str(rules.taker_fee),
            "notional_usdt": str(notional), "funding_usdt": str(notional * funding),
            "liquidation_price": str(liquidation(avg, plan.direction, plan.leverage))}

    preview["single_exit_fallback"] = single
    if single:
        preview["single_exit_reason"] = "合法张数不足以分批止盈，跳过第一档，按最终目标、移动止盈或止损全平"
    combined = portfolio([*active, dict(instrument=symbol, budget_preview=preview)], context.get("technical", {}))
    if not check(checks, "其他币风险 USDT", combined["alt_risk_usdt"], account.equity * limits.max_alt_risk_pct / 100, "≤"):
        raise RiskViolation("山寨币合计风险超限")
    if any(not check(checks, "同向相关性", x["exposure_correlation"], limits.max_correlation, "<") for x in combined["pairs"]):
        raise RiskViolation("同向相关性过高")
    preview["portfolio"] = combined
    return preview


class RiskManager:
    def __init__(self, settings):
        self.path = settings.resolved_data_dir() / "limits.json"
        self.limits = Limits.model_validate_json(self.path.read_text("utf8")) if self.path.exists() else Limits(
            max_order_notional_usdt=settings.risk_max_order_notional_usdt,
            max_total_exposure_usdt=settings.risk_max_total_exposure_usdt,
            max_daily_loss_usdt=settings.risk_max_daily_loss_usdt)
        self.kill_switch = self.daily_halt = self.weekly_halt = False
        self.day = None
        self.opening_equity = self.daily_pnl = ZERO
        self.loss_streak = 0
        self.cooldown_until = 0
        self.peaks = []
        self.profit_peak = ZERO
        self.profit_halt = False
        self.trades = []

    @property
    def profit_locked(self):
        threshold = self.limits.profit_lock_trigger_pct
        return bool(threshold and self.opening_equity and self.profit_peak >= self.opening_equity * threshold / 100)

    def strategy_factor(self, strategy, regime, group=None):
        rows = [r for r in self.trades if r["strategy_type"] == strategy and r["regime"] == regime
                and r.get("net_pnl_usdt") is not None and
                (not group or not r.get("instrument") or category(r["instrument"]) == group)][-30:]
        values = [v for r in rows if (v := risk_return(r)) is not None]
        pnl = [D(r["net_pnl_usdt"]) for r in rows]
        if underperforming(values) or (len(pnl) >= 20 and sum(pnl[:-10]) < 0 and sum(pnl[-10:]) < 0):
            return D(".5")
        return D(1)

    def observe(self, account: Account, now=None):
        now = time() if now is None else now
        today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
        if today != self.day:
            self.day = today
            self.opening_equity = account.equity
            self.daily_halt = self.profit_halt = False
            self.profit_peak = ZERO
        self.daily_pnl = account.equity - self.opening_equity
        self.profit_peak = max(self.profit_peak, self.daily_pnl)
        if self.profit_locked and self.daily_pnl <= self.profit_peak * (1 - self.limits.profit_giveback_pct / 100):
            self.profit_halt = True
        if self.opening_equity and -self.daily_pnl >= min(self.limits.max_daily_loss_usdt,
                                                         self.opening_equity * self.limits.max_daily_loss_pct / 100):
            self.daily_halt = True
        while self.peaks and self.peaks[0][0] < now - 7 * 86400:
            self.peaks.pop(0)
        while self.peaks and D(self.peaks[-1][1]) <= account.equity:
            self.peaks.pop()
        self.peaks.append([now, str(account.equity)])
        peak = D(self.peaks[0][1])
        if peak > 0 and (peak - account.equity) * 100 >= peak * self.limits.max_drawdown_7d_pct:
            self.weekly_halt = True

    def record_exit(self, stopped, now):
        self.loss_streak = self.loss_streak + 1 if stopped else 0
        if self.loss_streak >= 2:
            self.cooldown_until = now + self.limits.cooldown_minutes * 60

    def ensure_running(self):
        if self.kill_switch or self.weekly_halt or self.loss_streak >= 3:
            raise RiskViolation("已暂停托管")
        if self.profit_halt:
            raise RiskViolation("已触发日内利润回撤保护")
        if self.daily_halt:
            raise RiskViolation("已触发日亏损熔断")
        if time() < self.cooldown_until:
            raise RiskViolation("连续止损冷静期")

    def update_limits(self, patch):
        self.limits = Limits.model_validate({**self.limits.model_dump(),
            **patch.model_dump(exclude_unset=True, exclude={"kill_switch"})})
        atomic_write_json(self.path, self.limits.model_dump(mode="json"))

    def view(self):
        return {**self.limits.model_dump(mode="json"), "kill_switch": self.kill_switch, "daily_halt": self.daily_halt,
                "weekly_halt": self.weekly_halt, "daily_pnl_usdt": str(self.daily_pnl),
                "profit_locked": self.profit_locked, "profit_halt": self.profit_halt, "profit_peak": str(self.profit_peak),
                "loss_streak": self.loss_streak, "cooldown_until": self.cooldown_until}
