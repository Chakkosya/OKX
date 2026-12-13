import asyncio
import os
from bisect import bisect_right
from contextlib import contextmanager
from decimal import Decimal as D
from random import Random
from statistics import mean, pstdev

from backend.okx.models import InstrumentRules, TAKER_FEE, liquidation
from backend.risk import MAJORS, stress_ok

SLIP = D(".0003")


def simulate(job, paths=600):
    neutral = job.get("strategy_type") in ("left_rebound", "range_swing")
    piece = _simulate_paths(job, paths, neutral)
    if neutral:
        historical = _simulate_paths(job, paths, False)
        piece.update(raw_total=historical["total"], raw_tails=historical["tails"], raw_missed=historical["missed"])
    return piece if "shard" in job else combine([piece])


def _simulate_paths(job, paths, neutral):
    spec = InstrumentRules(**{k: D(v) if k != "ct_val_ccy" else v for k, v in job["rules"].items()})
    sign = 1 if job["direction"] == "long" else -1
    entries = job["entries"]
    entry = sum(D(e["price"]) * D(e["weight"]) for e in entries) / sum(D(e["weight"]) for e in entries)
    sl, tp1, tp2 = (D(job[k]) for k in ("hard_stop_loss", "tp1", "tp2"))
    lev = job["leverage"]
    size = spec.base(max(spec.minimum_size, spec.contracts(D(1000) / entry)))
    returns = [D(str(x)) for x in job["returns_4h"]]
    vol = max(pstdev(returns), D(str(job["atr_pct_4h"])) / 200)
    rate = D(str(job["funding_rate_pct"])) * sign / 100
    period = int(D(str(job["funding_interval_hours"])) * 3600)
    fraction = D(job.get("partial_fraction", ".5"))
    drift = mean(returns)
    shocks = [(x - drift) / 2 + (0 if neutral else drift / 4) for x in returns]
    rng = Random(42 + job.get("shard", 0))
    stops = tails = partials = reversals = missed = incomplete = payments = trailing = 0
    profits = []
    hours = job["holding_hours"]
    ttl = min(hours, job.get("ttl_hours", hours))
    start = int(job.get("as_of", 0))
    first_fee = int(job.get("next_funding_time") or (start // period + 1) * period)
    while first_fee <= start:
        first_fee += period
    fee = D(str(job.get("taker_fee", spec.taker_fee)))
    flow = job.get("orderflow") or {}
    slip = max(SLIP, D(flow.get("spread_bps", "0")) / 20000)
    available = flow.get("ask_depth" if sign > 0 else "bid_depth")
    capacity = spec.base(D(available)) if available else size
    leg_weights = [D(e["weight"]) / max(spec.tick, abs(D(e["price"]) - sl)) for e in entries]
    total = sum(leg_weights)
    legs = [(D(e["price"]), D(e["trigger_price"]) if e.get("trigger_price") else None,
             size * w / total) for e, w in zip(entries, leg_weights)]
    trail_pct = D(job.get("trailing_pct") or 0) / 100
    trail_atr = D(job.get("trailing_atr_mult") or 0) * entry * D(str(job["atr_pct_4h"])) / 100
    start_price = D(str(job.get("price") or entry))
    single = job.get("single_exit_fallback", False)
    for _ in range(paths):
        price, stop = start_price, sl
        current = avg = paid = pnl = best = filled = D(0)
        stopped = took = False
        fee_at = first_fee
        pending = dict(enumerate(legs))
        confirmed = set()
        for hour in range(hours + 1):
            if hour:
                shock = rng.choice(shocks)
                if rng.random() < .015:
                    shock += D(str(rng.gauss(0, 3))) * vol
                price = max(spec.tick, spec.round_price(price * (1 + shock) + spec.tick / 2))
            if stopped:
                if sign * (price - avg) > 0:
                    reversals += 1
                    break
                continue
            while fee_at <= start + hour * 3600:
                cost = price * current * rate
                paid += cost
                pnl -= cost
                payments += int(current > 0)
                fee_at += period
            if hour >= ttl or sign * (price - tp1) >= 0 or sign * (price - stop) <= 0:
                pending.clear()
            for idx, (px, trigger, target) in list(pending.items()):
                if trigger and idx not in confirmed:
                    if sign * (price - trigger) < 0:
                        continue
                    confirmed.add(idx)
                if sign * (price - px) > 0:
                    continue
                del pending[idx]
                quantity = min(target, capacity)
                if rng.random() < .12:
                    quantity *= D(".5")
                if not quantity:
                    continue
                fill = price + sign * min(abs(px - price), price * slip)
                avg = (avg * current + fill * quantity) / (current + quantity)
                current += quantity
                filled += quantity
                paid += fill * quantity * fee
                pnl -= fill * quantity * fee
            if not current:
                if not pending:
                    break
                continue
            hit = sign * (price - stop) <= 0
            if sign * (price - liquidation(avg, job["direction"], lev)) <= 0:
                tails += 1
            trailed = False
            if took or single and sign * (price - tp1) >= 0:
                if not took:
                    took, best = True, price
                best = max(best, price, key=lambda x: sign * x)
                distances = [x for x in (trail_atr, trail_pct * best) if x]
                trailed = bool(distances and sign * (best - price) >= min(distances))
            final = sign * (price - tp2) >= 0 or hour == hours or trailed
            partial = not single and not took and not final and not hit and sign * (price - tp1) >= 0
            if not (hit or final or partial):
                continue
            quantity = current * fraction if partial else current
            impact = slip * (1 + quantity / capacity) if capacity else slip
            exit_px = price * (1 - sign * impact)
            cost = quantity * exit_px * fee
            pnl += quantity * sign * (exit_px - avg) - cost
            paid += cost
            current -= quantity
            if partial:
                took, best = True, price
                partials += 1
                if job.get("move_sl_to_breakeven", True):
                    stop = spec.round_price((avg + sign * paid / current) / (1 - sign * fee), up=sign > 0)
            elif hit and stop == sl:
                stopped = True
                stops += 1
            else:
                trailing += int(trailed)
                break
        missed += int(not filled)
        incomplete += int(0 < filled < size * D(".999999"))
        profits.append(pnl)
    profits.sort()
    piece = dict(instrument=job["instrument"], paths=paths, notional_usdt=str(size * entry),
                 missed=missed, incomplete=incomplete, payments=payments, trailing=trailing,
                 stops=stops, tails=tails, partials=partials, reversals=reversals,
                 total=str(sum(profits)), worst=list(map(str, profits[:max(40, paths // 100)])))
    return piece


def combine(pieces):
    paths = sum(p["paths"] for p in pieces)
    stops, tails, partials, reversals = (sum(p[k] for p in pieces) for k in ("stops", "tails", "partials", "reversals"))
    worst = sorted(D(v) for p in pieces for v in p["worst"])[:max(1, paths // 100)]
    expectation = sum(D(p["total"]) for p in pieces) / paths
    entered = paths - sum(p.get("missed", 0) for p in pieces)
    raw_ev = sum(D(p.get("raw_total", p["total"])) for p in pieces) / paths
    raw_entered = paths - sum(p.get("raw_missed", p.get("missed", 0)) for p in pieces)
    raw_tail = sum(p.get("raw_tails", p["tails"]) for p in pieces) / max(1, raw_entered)
    return {"raw_ev_usdt": str(raw_ev), "cpu_seconds": sum(p.get("cpu_seconds", 0) for p in pieces), "fill_prob": entered / paths, "partial_fill_prob": sum(p.get("incomplete", 0) for p in pieces) / paths,
            "funding_events": sum(p.get("payments", 0) for p in pieces),
            "trailing_prob": sum(p.get("trailing", 0) for p in pieces) / max(1, entered),
            "instrument": pieces[0]["instrument"], "paths": paths, "notional_usdt": pieces[0]["notional_usdt"],
            "hit_sl_prob": stops / max(1, entered), "stop_reversal_prob": reversals / stops if stops else None,
            "tp1_prob": partials / max(1, entered), "tail_liquidation_prob": max(raw_tail, tails / max(1, entered)),
            "cvar_99_usdt": str(-mean(worst)), "expected_value_usdt": str(expectation)}


def for_budget(report, budget):
    """Express the simulation's monetary results at the reserved position size."""
    if not report.get("notional_usdt") or report["notional_usdt"] == budget["notional_usdt"]:
        return report
    scale = D(budget["notional_usdt"]) / D(report["notional_usdt"])
    return {**report, "notional_usdt": budget["notional_usdt"],
            **{key: str(D(report[key]) * scale) for key in ("expected_value_usdt", "raw_ev_usdt", "cvar_99_usdt") if key in report}}


def replay(job, history):
    end = job["as_of"]
    frames = [frame for frame in history.get("frames", []) if end - 180 * 86400 <= frame["timestamp"] <= end]
    symbol = job["instrument"]
    sign = 1 if job["direction"] == "long" else -1
    sl, first, last = (D(job[k]) / 100 for k in ("sl_pct", "tp1_pct", "tp2_pct"))
    fraction = D(job.get("partial_fraction", ".5"))
    costs = D(str(job.get("taker_fee", TAKER_FEE))) + D(str(job.get("slip", SLIP)))
    rates = history.get("funding", {})
    stamps = {s: [item[0] for item in points] for s, points in rates.items()}
    trades, next_entry = [], {}
    fine_count = 0

    def quotes(i, s, start):
        prev = start
        for later in frames[i + 1:]:
            ts = later["timestamp"]
            if ts - prev > 6 * 3600 or s not in later["prices"]:
                return
            bars = later.get("intraday", {}).get(s, [])
            for close, high, low, price in bars:
                if close - 900 < start or close <= prev:
                    continue
                if close - prev > 1800:
                    return
                yield close, high, low, price, later.get("emergency_exit", later.get("halted")) if close == ts else False, True
                prev = close
            if ts > prev:
                price = later["prices"][s]
                yield ts, price, price, price, later.get("emergency_exit", later.get("halted")), False
                prev = ts

    single = job.get("single_exit_fallback", False)
    for i, frame in enumerate(frames):
        if frame.get("halted") or frame.get("regime") != job["regime"]:
            continue
        start = frame["timestamp"]
        for s, factor in frame.get("factors", {}).items():
            if (s in MAJORS) != (symbol in MAJORS) or s not in frame["prices"] or start < next_entry.get(s, 0):
                continue
            trend = sign * D(str(factor["trend_pct"]))
            rs = sign * D(str(factor["metrics"]["rs_vs_btc_7d"]))
            if not {"relative_strength_breakout": rs > 0 and trend > 0, "left_rebound": trend < 0,
                    "trend_pullback": trend > 0, "right_confirmation": rs > 0,
                    "range_swing": abs(trend) < 5}[job["strategy_type"]]:
                continue
            entry = D(str(frame["prices"][s]))
            remaining, pnl, cutoff, last_payment = D(1), -costs, -sl, start
            cursor = bisect_right(stamps.get(s, []), start)
            fine = False
            peak = D(0)
            for ts, high, low, price, halted, intraday in quotes(i, s, start):
                fine |= intraday
                next_cursor = bisect_right(stamps.get(s, []), ts, lo=cursor)
                payments = rates.get(s, [])[cursor:next_cursor]
                if any(mark is None for _, _, mark in payments) or ts - last_payment >= 28800 and not payments:
                    break
                if payments:
                    last_payment = payments[-1][0]
                if ts - last_payment > 28800:
                    break
                pnl -= remaining * sign * sum(D(str(rate)) * D(str(mark)) / entry for _, rate, mark in payments)
                cursor = next_cursor
                move = sign * (D(str(price)) / entry - 1)
                adverse, favorable = sorted(sign * (D(str(q)) / entry - 1) for q in (low, high))
                # Use the protective exit first when both prices are crossed inside a bar.
                hit = adverse <= cutoff
                if not single and not hit and remaining == 1 and favorable >= first:
                    remaining -= fraction
                    pnl += fraction * (first - (1 + sign * first) * costs)
                    if job.get("move_sl_to_breakeven", True):
                        cutoff = 2 * costs / remaining
                if hit or favorable >= last or halted or ts >= start + job["holding_hours"] * 3600:
                    fill = min(move, cutoff) if hit else last if favorable >= last else move
                    pnl += remaining * (fill - (1 + sign * fill) * costs)
                    trades.append((ts, s, pnl, start))
                    fine_count += int(fine)
                    next_entry[s] = ts
                    break
                if remaining < 1 or single and max(peak, favorable) >= first:
                    peak = max(peak, favorable)
                    if job.get("trailing_pct"):
                        cutoff = max(cutoff, peak - (1 + sign * peak) * D(job["trailing_pct"]) / 100)
                    if job.get("trailing_atr_mult") and factor["metrics"].get("atr_pct_4h"):
                        cutoff = max(cutoff, peak - D(str(factor["metrics"]["atr_pct_4h"])) * D(job["trailing_atr_mult"]) / 100)
    values = [v for _, _, v, _ in sorted(trades)]
    wins, losses = [v for v in values if v > 0], [-v for v in values if v < 0]
    equity = peak = D(1)
    dd = D(0)
    for value in values:
        equity *= 1 + value
        peak = max(peak, equity)
        dd = max(dd, 1 - equity / peak)
    windows = []
    if frames:
        day = 86400
        split = frames[0]["timestamp"] + 28 * day
        while split + 7 * day <= frames[-1]["timestamp"]:
            train = [v for ts, _, v, start in trades if start >= split - 28 * day and ts < split]
            test = [v for ts, _, v, start in trades if start >= split and ts < split + 7 * day]
            if train and test:
                windows.append(dict(start=split, train=len(train), test=len(test), train_mean=str(mean(train)),
                                    test_mean=str(mean(test)), win_rate=sum(v > 0 for v in test) / len(test)))
            split += 7 * day
    return {"instrument": symbol, "sample_size": len(values), "own_samples": sum(s == symbol for _, s, _, _ in trades),
            "samples_15m": fine_count, "windows": windows,
            "win_rate": len(wins) / len(values) if values else None,
            "payoff_ratio": str(mean(wins) / mean(losses)) if wins and losses else None,
            "max_drawdown_pct": str(100 * dd) if values else None}


@contextmanager
def modal_client(credentials):
    if not credentials:
        yield None
        return
    import modal
    client = modal.Client.from_credentials(*credentials)
    try:
        yield client
    finally:
        client.close()


def remote_map(app, name, jobs, credentials=None):
    import modal
    with modal_client(credentials) as client:
        function = modal.Function.from_name(app, name, client=client) if client else modal.Function.from_name(app, name)
        if name == "simulate_trade_plan_batch" and len(jobs) == 1:
            pieces = list(function.map([dict(jobs[0], shard=index) for index in range(4)]))
            return [combine(pieces)]
        return list(function.map(jobs))


def modal_failure(exc, app, stage, seconds, credentials):
    kind = type(exc).__name__
    if isinstance(exc, TimeoutError):
        return f"Modal {stage}超时（等待上限 {seconds} 秒），请检查函数日志或调高工具超时"
    if kind == "NotFoundError":
        return f"Modal 未找到 {app} 的{stage}函数，请在接入设置中检查云端应用"
    if kind in ("AuthError", "PermissionDeniedError"):
        return f"Modal {stage}授权失败（{kind}），请核对登录工作区与函数调用权限"
    from backend.integrations.ai_engine import _sanitize_detail
    secrets = credentials or (os.getenv("MODAL_TOKEN_ID"), os.getenv("MODAL_TOKEN_SECRET"))
    detail = _sanitize_detail(" ".join(str(exc).split()), secrets)[:180]
    return f"Modal {stage}失败（{kind}）" + (f" · {detail}" if detail else "，请检查云端函数日志")


async def cloud_batch(app, jobs, *, replaying, meter, probe=False):
    if meter and not meter.available():
        return [], "Modal 月度估算预算已用完，已跳过云端计算"
    name = "replay_trade_plan_history" if replaying else "simulate_trade_plan_batch"
    stage = "回放" if replaying else "网格压测" if len(jobs) > 1 else "压测"
    store = meter.t.store if meter else None
    credentials = store.modal_credentials() if store else None
    seconds = (store.state.tool_timeout_seconds if store else 60) * 3 // 4
    try:
        options = {"credentials": credentials} if credentials else {}
        rows = await asyncio.wait_for(asyncio.to_thread(remote_map, app, name, jobs, **options), seconds)
        if len(rows) != len(jobs):
            raise ValueError(f"期望 {len(jobs)} 份报告，收到 {len(rows)} 份")
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError("云端报告格式错误，请检查部署版本")
    except Exception as exc:
        reason = modal_failure(exc, app, stage, seconds, credentials)
        if meter and not probe:
            meter.record([], app=app, stage=stage, failure=reason)
        return [], reason
    if meter:
        meter.record(rows, app=app, stage=stage, probe=probe)
    return rows, ""


async def batch(jobs, *, app="", history=None, meter=None):
    fallback = {}
    if app:
        rows, reason = await cloud_batch(app, jobs, replaying=history is not None, meter=meter)
        if reason:
            fallback["fallback_reason"] = reason
        elif history is not None and any(row.get("history_missing") for row in rows):
            fallback["fallback_reason"] = "Modal 尚无历史行情，已转本地回放"
        else:
            return [dict(r, engine="modal") for r in rows]

    def local():
        data = history() if callable(history) else history
        return [dict(simulate(j) if history is None else replay(j, data), engine="local_fallback", **fallback) for j in jobs]
    return await asyncio.to_thread(local)


async def optimize(job, cap, app, meter=None, limits=None):
    px = mean(D(p) for p in job["entry_zone"])
    sign = 1 if job["direction"] == "long" else -1
    tick = D(job["rules"]["tick"])
    jobs = []
    for leverage in range(1, cap + 1):
        for mult in (D(1), D("1.5"), D(2), D("2.5")):
            stop = (px - sign * px * D(str(job["atr_pct_4h"])) / 100 * mult) // tick * tick
            if stop <= 0:
                continue
            jobs.append(dict(job, leverage=leverage, sl_atr_mult=str(mult), hard_stop_loss=str(stop),
                             entries=[dict(price=str(px), weight="1")], tp1=str((px + D(job["target_tp"])) / 2),
                             tp2=job["target_tp"], holding_hours=24))
    results = await batch(jobs, app=app, meter=meter)
    grid = [{**r, **{k: j[k] for k in ("leverage", "sl_atr_mult", "hard_stop_loss")}} for r, j in zip(results, jobs)]
    best = max((r for r in grid if stress_ok(r, limits)), default=None,
               key=lambda r: D(r["expected_value_usdt"]) * r["leverage"] / (1 + abs(D(r["cvar_99_usdt"]))))
    return {"best": best, "grid": grid, "engine": grid[0]["engine"] if grid else "local_fallback",
            "fallback_reason": grid[0].get("fallback_reason") if grid else None}
