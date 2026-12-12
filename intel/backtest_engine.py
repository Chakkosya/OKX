from bisect import bisect_left
from math import sqrt
from statistics import mean, stdev
from uuid import uuid4

from pydantic import BaseModel, Field

from intel.config import IntelConfig, utc_iso
from intel.models import Example, feature_vector, fit_calibrator, select_candidates
from intel.universe import BTC, DAY

FUNDING_INTERVAL = 8 * 3600
YEAR = 365 * DAY
MAX_LOOKBACK_DAYS = 180


class BacktestParams(BaseModel):
    lookback_days: int = Field(90, ge=3, le=MAX_LOOKBACK_DAYS)
    train_days: int = Field(14, ge=1, lt=MAX_LOOKBACK_DAYS)
    test_days: int = Field(7, ge=1, le=60)
    holding_hours: int = Field(24, ge=4, le=72)
    fee_bps: float = Field(5, ge=0, le=100)
    slippage_bps: float = Field(3, ge=0, le=100)


class BacktestDataError(ValueError):
    pass


def archive_market(history: dict, frame: dict, funding: dict, marks: dict) -> None:
    frames = history.setdefault("frames", [])
    cutoff = frame["timestamp"] - MAX_LOOKBACK_DAYS * DAY
    frames[:] = [row for row in frames if row["timestamp"] >= cutoff]
    frames.append(frame)
    rates = history.setdefault("funding", {})
    for symbol, observed in funding.items():
        known = {point[0]: point for point in rates.get(symbol, [])}
        prices = marks.get(symbol, {})
        for point in observed:
            mark = prices.get(point.timestamp)
            if mark is not None or point.timestamp not in known:
                known[point.timestamp] = (point.timestamp, point.value, mark)
        rates[symbol] = [known[ts] for ts in sorted(known)]
    for symbol, points in list(rates.items()):
        points = [point for point in points if point[0] >= cutoff]
        if points:
            rates[symbol] = points
        else:
            del rates[symbol]


def trade_return(direction: str, entry: float, exit_price: float, funding_payments: list[float],
                 params: BacktestParams) -> tuple[float, float]:
    """Returns are fractions of the reference entry notional."""
    side = 1 if direction == "LONG" else -1
    slip = params.slippage_bps / 10_000
    opened = entry * (1 + side * slip)
    closed = exit_price * (1 - side * slip)
    fees = (opened + closed) * params.fee_bps / 10_000 / entry
    funding = side * sum(funding_payments)
    slippage_cost = slip * (1 + exit_price / entry)
    return side * (closed - opened) / entry - fees - funding, fees + funding + slippage_cost


def _labels(frames: list[dict], evaluation_start: float, holding: int) -> list[Example]:
    timestamps = [row["timestamp"] for row in frames]
    labels = []
    for index, frame in enumerate(frames):
        target = frame["timestamp"] + holding
        finish = bisect_left(timestamps, target, lo=index + 1)
        if finish == len(frames) or timestamps[finish] > evaluation_start:
            break
        if timestamps[finish] > target + 4 * 3600:
            continue
        exit_prices = frames[finish]["prices"]
        for symbol, factor in frame["factors"].items():
            entry = frame["prices"].get(symbol)
            exit_price = exit_prices.get(symbol)
            if entry is None:
                continue
            if exit_price is None:
                raise BacktestDataError(f"{symbol} 缺少历史训练标签所需的离场价格")
            profitable = exit_price > entry if factor["direction"] == "LONG" else exit_price < entry
            labels.append(Example(frame["timestamp"], timestamps[finish], feature_vector(factor), int(profitable)))
    return labels


def _funding_cost(symbol: str, entry: dict, exit_frame: dict, rates: list) -> list[float]:
    start, end = entry["timestamp"], exit_frame["timestamp"]
    payments = [point for point in rates if start < point[0] <= end]
    before = next((point[0] for point in reversed(rates) if point[0] <= start), start)
    boundaries = [before, *(point[0] for point in payments), end]
    if (not rates or (not payments and end - start >= FUNDING_INTERVAL)
            or any(b - a > FUNDING_INTERVAL for a, b in zip(boundaries, boundaries[1:]))):
        raise BacktestDataError(f"{symbol} 缺少持仓期间的实际资金费率")
    result = []
    for _, rate, mark in payments:
        if mark is None:
            raise BacktestDataError(f"{symbol} 缺少资金费结算时的标记价格")
        result.append(rate * mark / entry["prices"][symbol])
    return result


def _window_picks(frame: dict, model) -> list[dict]:
    if frame["halted"]:
        return []
    config = IntelConfig.model_validate(frame["selection_config"])
    picks, _ = select_candidates(frame["universe"], frame["factors"], model, config, frame["prices"])
    return picks


def _simulate(frames: list[dict], funding: dict, picks: list[dict], multiplier: float,
              params: BacktestParams) -> tuple[list, list, float, float]:
    if not frames:
        return [], [], 0.0, 0.0
    times = [row["timestamp"] for row in frames]
    periods, trades, cost = [], [], 0.0
    index = 0
    while index < len(frames) - 1:
        entry = frames[index]
        end = bisect_left(times, entry["timestamp"] + params.holding_hours * 3600, lo=index + 1)
        if end >= len(frames):
            break
        finish = frames[end]
        if finish["timestamp"] - entry["timestamp"] > (params.holding_hours + 4) * 3600:
            raise BacktestDataError("历史巡检有缺口，无法按预定持有期结算")
        pnl = []
        for pick in picks:
            symbol = pick["symbol"]
            entry_price = entry["prices"].get(symbol)
            exit_price = finish["prices"].get(symbol)
            if entry_price is None or exit_price is None:
                raise BacktestDataError(f"{symbol} 缺少进出场价格，无法结算该历史窗口")
            payments = _funding_cost(symbol, entry, finish, funding.get(symbol, []))
            value, friction = trade_return(pick["direction"], entry_price, exit_price, payments, params)
            pnl.append(value)
            cost += friction * multiplier / len(picks)
        benchmark = finish["prices"][BTC] / entry["prices"][BTC] - 1
        periods.append((finish["timestamp"], mean(pnl) * multiplier if pnl else 0.0, benchmark))
        trades.extend(pnl)
        index = end
    duration = periods[-1][0] - times[0] if periods else 0.0
    return periods, trades, cost, duration


def _return(values: list[float]) -> float:
    equity = 1.0
    for value in values:
        equity *= max(0.0, 1 + value)
    return equity - 1


def _sharpe(values: list[float], duration: float) -> float:
    deviation = stdev(values) if len(values) > 1 else 0
    return mean(values) / deviation * sqrt(len(values) * YEAR / duration) if deviation and duration else 0.0


def overfit_check(in_sharpe: float, out_sharpe: float, in_return: float, out_return: float,
                  total_trades: int) -> dict:
    if total_trades < 5:
        return {"level": "MEDIUM", "label_zh": "样本偏少", "reason_zh": "样本外成交不足，过拟合风险暂难判断"}
    if (in_sharpe >= 0.5 and out_sharpe < 0) or (
        in_sharpe >= 1 and out_sharpe < in_sharpe * 0.4 and in_return - out_return > 0.02
    ):
        return {"level": "HIGH", "label_zh": "高风险", "reason_zh": "样本外夏普明显回落，收益也显著衰减"}
    if in_sharpe - out_sharpe > 0.5 or in_return - out_return > 0.02 or out_sharpe < 0:
        return {"level": "MEDIUM", "label_zh": "需要观察", "reason_zh": "样本外夏普或收益仍需更多窗口验证"}
    return {"level": "LOW", "label_zh": "低风险", "reason_zh": "样本外夏普和收益未出现明显衰减"}


def evaluate_window(window: dict) -> dict:
    train, test, funding, params = (window[key] for key in ("train", "test", "funding", "params"))
    params = BacktestParams.model_validate(params)
    start = window["test_start"]
    labels = _labels(train, start, params.holding_hours * 3600)
    model = fit_calibrator(labels, start)
    in_picks = _window_picks(train[0], model)
    out_picks = _window_picks(train[-1], model)
    inside, _, _, in_duration = _simulate(train, funding, in_picks, train[0]["exposure_multiplier"], params)
    outside, trades, cost, out_duration = _simulate(test, funding, out_picks, train[-1]["exposure_multiplier"], params)
    return {"test_start": start, "test_end": window["test_end"], "train_start": window["train_start"],
            "inside": inside, "outside": outside, "trades": trades, "cost": cost,
            "in_duration": in_duration, "out_duration": out_duration, "model_meta": model.metadata(),
            "selected_symbols": [item["symbol"] for item in out_picks]}


def empty_backtest() -> dict:
    return {"run_id": None, "ran_at": None, "params": BacktestParams().model_dump(),
            "summary": dict.fromkeys(("total_return_pct", "annualized_return_pct", "max_drawdown_pct",
                                      "sharpe_ratio", "win_rate_pct", "total_trades", "total_fees_and_funding_pct",
                                      "in_sample_sharpe", "out_of_sample_sharpe"), 0),
            "overfit_check": {"level": "MEDIUM", "label_zh": "等待回测", "reason_zh": "暂无样本外结果"},
            "plain_diagnosis_zh": "需要先积累真实巡检历史才能运行回测", "equity_curve": [], "window_reports": []}


def run_backtest(history: dict, params: BacktestParams, now: float, map_fn=None) -> dict:
    if params.train_days + params.test_days > params.lookback_days:
        raise BacktestDataError("训练窗与测试窗之和不能超过回看天数")
    if params.holding_hours > params.test_days * 24:
        raise BacktestDataError("持有时间不能超过测试窗")
    frames = sorted((row for row in history.get("frames", [])
                     if now - params.lookback_days * DAY <= row["timestamp"] <= now),
                    key=lambda row: row["timestamp"])
    if not frames:
        raise BacktestDataError("暂无历史巡检数据，请积累训练窗与测试窗所需的实际记录")
    beginning, end = frames[0]["timestamp"], frames[-1]["timestamp"]
    windows = []
    train_length, test_length = params.train_days * DAY, params.test_days * DAY
    start = beginning + train_length
    times = [row["timestamp"] for row in frames]
    while start + test_length <= end:
        end_time = start + test_length
        train = frames[bisect_left(times, start - train_length):bisect_left(times, start)]
        # The next window's opening quote can also settle the final position of this window.
        test = frames[bisect_left(times, start):bisect_left(times, end_time) + 1]
        duration = test[-1]["timestamp"] - test[0]["timestamp"] if test else 0
        if len(train) < 2 or duration < params.holding_hours * 3600:
            raise BacktestDataError("历史巡检覆盖不足，无法完成滚动窗口")
        symbols = train[0]["factors"].keys() | train[-1]["factors"].keys()
        rates = {symbol: [point for point in history.get("funding", {}).get(symbol, [])
                          if start - train_length - FUNDING_INTERVAL <= point[0]
                          <= test[-1]["timestamp"]] for symbol in symbols}
        windows.append({"train": train, "test": test, "funding": rates, "params": params.model_dump(),
                        "train_start": start - train_length, "test_start": start, "test_end": end_time})
        start = end_time
    if not windows:
        raise BacktestDataError("历史巡检跨度不足，请等待完整训练窗和测试窗或缩短窗口")
    mapper = map_fn or (lambda inputs: map(evaluate_window, inputs))
    results = sorted(mapper(windows), key=lambda row: row["test_start"])
    return _summarize(results, params, now)


def _summarize(results: list[dict], params: BacktestParams, now: float) -> dict:
    inside, outside, trades, reports = [], [], [], []
    for row in results:
        in_returns = [r[1] for r in row["inside"]]
        out_returns = [r[1] for r in row["outside"]]
        inside.extend(in_returns)
        outside.extend(out_returns)
        trades.extend(row["trades"])
        reports.append({"train_start": utc_iso(row["train_start"]), "test_start": utc_iso(row["test_start"]),
                        "test_end": utc_iso(row["test_end"]), "total_trades": len(row["trades"]),
                        "in_sample_return_pct": _return(in_returns) * 100,
                        "out_of_sample_return_pct": _return(out_returns) * 100,
                        "in_sample_sharpe": _sharpe(in_returns, row["in_duration"]),
                        "out_of_sample_sharpe": _sharpe(out_returns, row["out_duration"]),
                        "model_meta": row["model_meta"], "selected_symbols": row["selected_symbols"]})
    in_duration = sum(row["in_duration"] for row in results)
    out_duration = sum(row["out_duration"] for row in results)
    in_sharpe, out_sharpe = _sharpe(inside, in_duration), _sharpe(outside, out_duration)
    equity = peak = benchmark = 1.0
    max_drawdown = 0.0
    curve = [{"timestamp": reports[0]["test_start"], "equity": equity,
              "drawdown_pct": 0.0, "btc_benchmark": benchmark}]
    for row in results:
        for timestamp, value, btc in row["outside"]:
            equity *= max(0.0, 1 + value)
            peak = max(peak, equity)
            drawdown = (equity / peak - 1) * 100
            max_drawdown = max(max_drawdown, -drawdown)
            benchmark *= 1 + btc
            curve.append({"timestamp": utc_iso(timestamp), "equity": equity,
                          "drawdown_pct": drawdown, "btc_benchmark": benchmark})
    total = equity - 1
    annualized = equity ** (YEAR / max(1, out_duration)) - 1
    comparable_inside = (1 + _return(inside)) ** (out_duration / in_duration) - 1 if in_duration else 0
    diagnostic = overfit_check(in_sharpe, out_sharpe, comparable_inside, total, len(trades))
    return {"run_id": uuid4().hex, "ran_at": utc_iso(now), "params": params.model_dump(),
            "summary": {"total_return_pct": total * 100, "annualized_return_pct": annualized * 100,
                        "max_drawdown_pct": max_drawdown, "sharpe_ratio": out_sharpe,
                        "win_rate_pct": mean(value > 0 for value in trades) * 100 if trades else 0,
                        "total_trades": len(trades), "total_fees_and_funding_pct": sum(row["cost"] for row in results) * 100,
                        "in_sample_sharpe": in_sharpe, "out_of_sample_sharpe": out_sharpe},
            "overfit_check": diagnostic,
            "plain_diagnosis_zh": f"{len(results)} 个样本外窗口，扣除手续费、滑点及资金费后净收益 {total:+.2%}。"
                                   f"{diagnostic['reason_zh']}。",
            "equity_curve": curve, "window_reports": reports}
