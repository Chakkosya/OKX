from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import exp, log, sqrt, tanh
from statistics import correlation, mean, pstdev

from intel.config import IntelConfig
from intel.data_pipeline import FOUR_HOURS, Market, align_closed_series, align_observations, empty_etf
from intel.universe import BTC, DAY

STATES = ("TREND_BULL", "TREND_BEAR", "RANGE_CHOP", "EXTREME_RISK")
STATE_LABELS = ("多头趋势", "空头趋势", "震荡整理", "极端风险")
# Daily realized volatility, blended trend, fear/greed and funding deviation.
EMISSION_MEANS = ((2.2, 2.5, 62, 0.7), (2.8, -2.5, 38, 0.9), (1.5, 0, 50, 0.5), (6.0, 0, 37, 2.1))
EMISSION_SIGMAS = ((1.8, 2.0, 24, 1.1), (2.0, 2.0, 24, 1.2), (1.2, 1.0, 24, 1.1), (3.0, 4.0, 29, 1.7))
TRANSITIONS = (
    (0.88, 0.02, 0.08, 0.02), (0.02, 0.88, 0.07, 0.03),
    (0.07, 0.07, 0.84, 0.02), (0.07, 0.10, 0.13, 0.70),
)
HIGH_VOL_HAZARD = (0.035, 0.055, 0.017, 0.25)
LABEL_HORIZON = DAY


def clamp(value: float, lower: float = 0.0, upper: float = 1.0) -> float:
    return min(upper, max(lower, value))


def sigmoid(value: float) -> float:
    return 1 / (1 + exp(-clamp(value, -40, 40)))


def pct_change(start: float, end: float) -> float:
    return (end / start - 1) * 100


def pearson(first: dict, second: dict) -> float:
    common = sorted(first.keys() & second.keys())
    if len(common) < 6:
        return 0.0
    try:
        return correlation([first[key] for key in common], [second[key] for key in common])
    except ValueError:
        return 0.0


def bar_returns(bars) -> dict[float, float]:
    return {bar.close_ts: pct_change(previous.close, bar.close)
            for previous, bar in zip(bars, bars[1:]) if previous.close_ts == bar.open_ts}


def regime_etf(market: Market, as_of: float) -> dict:
    # A current scrape does not establish when its rows were first published or revised.
    if market.as_of is not None and as_of < market.as_of:
        return empty_etf()
    cutoff = datetime.fromtimestamp(as_of, UTC).date()
    first, last = (cutoff - timedelta(days=7)).isoformat(), cutoff.isoformat()
    daily = [row for row in market.etf["daily"] if first <= row["date"] < last]
    if len(daily) == len(market.etf["daily"]):
        return market.etf
    totals = {}
    for symbol in ("btc", "eth"):
        rows = [row[f"{symbol}_musd"] for row in daily if row[f"{symbol}_musd"] is not None]
        totals[f"{symbol}_net_flow_musd_7d"] = sum(rows) if rows else None
    btc = totals["btc_net_flow_musd_7d"]
    label = "ETF 流向暂不可用" if btc is None else ("BTC ETF 净流入" if btc > 0 else
                                                   "BTC ETF 净流出" if btc < 0 else "BTC ETF 净流向持平")
    status = "ok" if all(value is not None for value in totals.values()) else "degraded"
    return {"status": status, **totals, "trend_label_zh": label, "daily": daily}


def btc_regime(market: Market, as_of_ts: float) -> dict:
    bars = align_closed_series(market.bars_4h.get(BTC, []), as_of_ts)
    daily = align_closed_series(market.btc_daily, as_of_ts)
    fear = align_observations(market.fear_greed, as_of_ts)
    funding = align_observations(market.funding.get(BTC, []), as_of_ts)
    live_funding = market.funding_live.get(BTC)
    posterior = [0.25, 0.25, 0.45, 0.05]
    for index in range(max(12, len(bars) - 42), len(bars)):
        bar = bars[index]
        sample = bars[max(0, index - 18):index + 1]
        returns = list(bar_returns(sample).values())
        realized = pstdev(returns) * sqrt(6) if len(returns) >= 2 else 0
        near = pct_change(mean(item.close for item in sample), bar.close)
        slope = pct_change(sample[0].close, bar.close) / 3
        days = [item.close for item in daily if item.close_ts <= bar.close_ts][-14:]
        position = pct_change(mean(days), bar.close) if days else near
        trend = 6 * tanh((0.45 * near + 0.30 * slope + 0.25 * position) / 6)
        sentiment = next((item.value for item in reversed(fear) if item.timestamp <= bar.close_ts), 50)
        rates = [item.value for item in funding if item.timestamp <= bar.close_ts][-21:]
        if index == len(bars) - 1:
            sentiment = fear[-1].value if fear else sentiment
            if live_funding is not None and live_funding.timestamp <= as_of_ts:
                rates.append(live_funding.value)
        funding_z = abs(rates[-1] - mean(rates[:-1])) / max(0.0003, pstdev(rates[:-1])) if len(rates) > 1 else 0
        features = (realized, trend, sentiment, min(6, funding_z))
        log_prob = [
            log(sum(posterior[i] * TRANSITIONS[i][j] for i in range(4)))
            - sum(0.5 * ((value - center) / scale) ** 2 + log(scale)
                  for value, center, scale in zip(features, EMISSION_MEANS[j], EMISSION_SIGMAS[j]))
            for j in range(4)
        ]
        weights = [exp(value - max(log_prob)) for value in log_prob]
        posterior = [value / sum(weights) for value in weights]
    state = max(range(4), key=posterior.__getitem__) if len(bars) >= 13 else 3
    etf = regime_etf(market, as_of_ts)
    risk = sum(prob * weight for prob, weight in zip(posterior, (24, 58, 40, 95)))
    flow = etf["btc_net_flow_musd_7d"]
    if flow is not None:
        if flow < 0:
            risk += min(18, -flow / 100)
        elif sum((row["btc_musd"] or 0) > 0 for row in etf["daily"]) >= 3:
            risk -= min(8, flow / 125)
    risk = round(clamp(max(risk, 80 if state == 3 else 0), 0, 100))
    remaining = posterior.copy() if len(bars) >= 13 else [0, 0, 0, 1]
    high_vol = {}
    for step in range(1, 19):
        remaining = [
            sum(remaining[i] * TRANSITIONS[i][j] for i in range(4)) * (1 - HIGH_VOL_HAZARD[j])
            for j in range(4)
        ]
        if step in (6, 18):
            high_vol[step] = round(clamp(1 - sum(remaining)), 4)
    fng = fear[-1].value if fear else None
    label = "暂无数据" if fng is None else "极度恐慌" if fng <= 24 else "恐慌" if fng <= 44 else (
        "中性" if fng <= 55 else "贪婪" if fng <= 74 else "极度贪婪"
    )
    live_price = market.prices.get(BTC) if market.market_timestamp is not None and market.market_timestamp <= as_of_ts else None
    return {"state": STATES[state], "state_label_zh": STATE_LABELS[state],
            "light": "RED" if risk >= 75 else "YELLOW" if risk >= 42 else "GREEN",
            "risk_score_0_100": risk, "high_vol_prob_24h": high_vol[6], "high_vol_prob_72h": high_vol[18],
            "fear_greed_index": fng, "fear_greed_label": label,
            "btc_price": live_price or (bars[-1].close if bars else None), "etf_7d_summary": etf}


def extract_factors(market: Market, symbol: str, as_of_ts: float) -> dict | None:
    bars = align_closed_series(market.bars_4h.get(symbol, []), as_of_ts)[-43:]
    btc = align_closed_series(market.bars_4h.get(BTC, []), as_of_ts)[-43:]
    if min(len(bars), len(btc)) < 43 or not (
        bars[-1].close_ts == btc[-1].close_ts == int(as_of_ts // FOUR_HOURS) * FOUR_HOURS
        and bars[-1].close_ts - bars[0].close_ts == btc[-1].close_ts - btc[0].close_ts == 7 * DAY
    ):
        return None
    returns = bar_returns(bars)
    btc_return = pct_change(btc[0].close, btc[-1].close)
    above = pct_change(bars[0].close, bars[-1].close)
    relative = above - btc_return
    last_close = bars[-1].close
    atr = mean(max(bar.high - bar.low, abs(bar.high - previous.close), abs(bar.low - previous.close))
               for previous, bar in zip(bars[-15:], bars[-14:]))
    if atr == 0:
        return None
    rates = align_observations(market.funding.get(symbol, []), as_of_ts)
    live = market.funding_live.get(symbol)
    rate = live if live and live.timestamp <= as_of_ts and (not rates or live.timestamp >= rates[-1].timestamp) else (
        rates[-1] if rates else None
    )
    oi = align_observations(market.open_interest.get(symbol, []), as_of_ts)
    previous_oi = next((item for item in reversed(oi) if item.timestamp <= as_of_ts - DAY), None)
    oi_change = None
    if (previous_oi and previous_oi.value > 0 and oi[-1].timestamp >= as_of_ts - 7200
            and previous_oi.timestamp >= as_of_ts - DAY - 7200):
        oi_change = pct_change(previous_oi.value, oi[-1].value)
    direction = "LONG" if relative + 0.5 * above >= 0 else "SHORT"
    return {
        "symbol": symbol, "direction": direction, "price": last_close, "returns": returns,
        "trend_pct": above,
        "metrics": {"rs_vs_btc_7d": relative, "funding_rate_pct": rate.value * 100 if rate else None,
                    "oi_change_24h_pct": oi_change, "atr_pct_4h": atr / last_close * 100,
                    "corr_with_btc_7d": pearson(returns, bar_returns(btc))},
    }


def feature_vector(factors: dict) -> tuple[float, ...]:
    metrics = factors["metrics"]
    side = 1 if factors["direction"] == "LONG" else -1
    return (clamp(side * metrics["rs_vs_btc_7d"] / 10, -4, 4),
            clamp(side * factors["trend_pct"] / 15, -4, 4),
            clamp(-side * (metrics["funding_rate_pct"] or 0) / 0.06, -4, 4),
            clamp((metrics["oi_change_24h_pct"] or 0) / 20, -4, 4),
            clamp(metrics["atr_pct_4h"] / 5, 0, 4), metrics["corr_with_btc_7d"])


def heuristic(factors: dict) -> float:
    relative, trend, funding, oi, atr, _ = feature_vector(factors)
    return clamp(0.50 + 0.18 * tanh(relative) + 0.15 * tanh(trend)
                 + 0.05 * tanh(funding) + 0.03 * tanh(oi) - 0.04 * atr, 0.05, 0.95)


def _linear(weights: tuple[float, ...], features: tuple[float, ...]) -> float:
    return weights[0] + sum(w * x for w, x in zip(weights[1:], features))


def fit_logistic(rows: list[tuple[tuple[float, ...], int]], penalty: float = 0.025) -> tuple[float, ...]:
    weights = [0.0] * (len(rows[0][0]) + 1)
    examples = [((1.0, *features), label) for features, label in rows]
    for _ in range(75):
        gradient = [0.0] * len(weights)
        for features, label in examples:
            error = sigmoid(sum(w * x for w, x in zip(weights, features))) - label
            for index, value in enumerate(features):
                gradient[index] += error * value
        for index, value in enumerate(gradient):
            weights[index] -= 0.18 * (value / len(examples) + (penalty * weights[index] if index else 0))
    return tuple(weights)


def platt_scaling(pairs: list[tuple[float, int]]) -> tuple[float, ...]:
    return fit_logistic([((score,), label) for score, label in pairs])


def isotonic_regression(pairs: list[tuple[float, int]]) -> list[tuple[float, float]]:
    counts: dict[float, list[int]] = {}
    for score, label in pairs:
        totals = counts.setdefault(score, [0, 0])
        totals[0] += label
        totals[1] += 1
    blocks = []
    for score, (positives, count) in sorted(counts.items()):
        blocks.append((score, positives, count))
        while len(blocks) >= 2 and blocks[-2][1] / blocks[-2][2] > blocks[-1][1] / blocks[-1][2]:
            end, right_sum, right_count = blocks.pop()
            _, left_sum, left_count = blocks.pop()
            blocks.append((end, left_sum + right_sum, left_count + right_count))
    return [(end, total / count) for end, total, count in blocks]


def isotonic_predict(blocks: list[tuple[float, float]], score: float) -> float:
    return next((value for end, value in blocks if score <= end), blocks[-1][1])


@dataclass(frozen=True)
class Example:
    timestamp: float
    label_at: float
    features: tuple[float, ...]
    label: int


@dataclass
class Calibrator:
    sample_size: int = 0
    method: str = "heuristic"
    weights: tuple[float, ...] = ()
    platt: tuple[float, ...] = ()
    isotonic: list[tuple[float, float]] | None = None

    def predict(self, factors: dict) -> float:
        if not self.weights:
            return heuristic(factors)
        score = _linear(self.weights, feature_vector(factors))
        probability = (isotonic_predict(self.isotonic, score) if self.method == "isotonic"
                       else sigmoid(_linear(self.platt, (score,))))
        weight = self.sample_size / (self.sample_size + 40)
        return clamp(weight * probability + (1 - weight) * heuristic(factors))

    def metadata(self) -> dict:
        return {"calibration_method": self.method, "sample_size": self.sample_size,
                "fallback_used": not self.weights,
                "note_zh": ("时间切分样本不足，使用多因子参考置信度" if not self.weights
                            else "基于时间切分的滚动样本外标签校准")}


def fit_calibrator(examples: list[Example], as_of: float) -> Calibrator:
    examples = sorted((row for row in examples if row.label_at <= as_of), key=lambda row: row.timestamp)
    times = sorted({row.timestamp for row in examples})
    if len(examples) < 64 or len(times) < 8 or len({row.label for row in examples}) < 2:
        return Calibrator(len(examples))
    blocks = []
    for lower, upper in ((4, 6), (6, 8), (8, 10)):
        first = times[len(times) * lower // 10]
        last = times[len(times) * upper // 10] if upper < 10 else float("inf")
        train = [(row.features, row.label) for row in examples if row.timestamp < first and row.label_at <= first]
        if len(train) < 20 or len({label for _, label in train}) < 2:
            continue
        model = fit_logistic(train)
        blocks.append([(_linear(model, row.features), row.label) for row in examples if first <= row.timestamp < last])
    if len(blocks) < 2:
        return Calibrator(len(examples))
    validation = blocks[-1]
    calib_train = [pair for block in blocks[:-1] for pair in block]
    if len(calib_train) < 20 or len({label for _, label in calib_train}) < 2:
        return Calibrator(len(examples))
    platt = platt_scaling(calib_train)
    isotonic = isotonic_regression(calib_train)
    platt_loss = mean((sigmoid(_linear(platt, (score,))) - label) ** 2 for score, label in validation)
    iso_loss = mean((isotonic_predict(isotonic, score) - label) ** 2 for score, label in validation)
    combined = calib_train + validation
    return Calibrator(len(examples), "isotonic" if iso_loss < platt_loss else "platt",
                      fit_logistic([(row.features, row.label) for row in examples]),
                      platt_scaling(combined), isotonic_regression(combined))


def historical_examples(market: Market, as_of: float) -> list[Example]:
    examples = []
    for symbol in market.bars_4h:
        bars = align_closed_series(market.bars_4h[symbol], as_of)
        prices = {bar.close_ts: bar.close for bar in bars}
        for bar in bars[-126:]:
            label_at = bar.close_ts + LABEL_HORIZON
            if label_at not in prices:
                continue
            factors = extract_factors(market, symbol, bar.close_ts)
            if factors is None:
                continue
            move = pct_change(bar.close, prices[label_at])
            side = 1 if factors["direction"] == "LONG" else -1
            examples.append(Example(bar.close_ts, label_at, feature_vector(factors), int(side * move > 0)))
    return examples


def select_candidates(rows: list[dict], factors: dict, model: Calibrator, config: IntelConfig,
                      prices: dict[str, float] | None = None, *, include_reserves=False) -> tuple[list[dict], list[dict]]:
    if config.majors_only:
        rows = [r for r in rows if r["symbol"] in config.major_symbols
                and r["avg_daily_volume_musd"] >= config.min_avg_daily_volume_musd]
    ranked = []
    for row in rows:
        symbol = row["symbol"]
        factor = factors.get(symbol)
        if factor is not None and (prices is None or symbol in prices):
            confidence = model.predict(factor)
            ranked.append((confidence, heuristic(factor), symbol))
    ranked.sort(key=lambda row: (-row[0], -row[1], row[2]))
    views = {row["symbol"]: {**row, "selected": False, "filter_note_zh": "近期行情数据不足",
                             "direction": None, "composite_score": None, "calibrated_confidence": None,
                             "metrics": factors[row["symbol"]]["metrics"] if row["symbol"] in factors else None}
             for row in rows}
    picks, reserves = [], []
    for confidence, composite, symbol in ranked:
        factor = factors[symbol]
        metrics = factor["metrics"]
        direction = factor["direction"]
        view = views[symbol]
        view.update(direction=direction, composite_score=round(composite * 100, 2),
                    calibrated_confidence=round(confidence, 6), metrics=metrics, change_7d_pct=factor["trend_pct"])
        if confidence < config.min_confidence_threshold:
            view["filter_note_zh"] = "置信度未达到门槛"
            continue
        reserve = len(picks) >= config.max_candidates
        if reserve:
            view["filter_note_zh"] = "排名暂未进入精选名额"
        elif picks:
            first = picks[0]["symbol"]
            corr = pearson(factor["returns"], factors[first]["returns"])
            if corr > config.correlation_dedup_threshold:
                view["filter_note_zh"] = f"与 {first} 同步程度较高（相关系数 {corr:.2f}），已去重"
                reserve = True
        if reserve and not include_reserves:
            continue
        price = factor["price"] if prices is None else prices[symbol]
        offset = min(0.95, 2 * metrics["atr_pct_4h"] / 100)
        invalidation = price * (1 - offset if direction == "LONG" else 1 + offset)
        reasons = [f"近 7 日相对 BTC 收益差为 {metrics['rs_vs_btc_7d']:+.2f} 个百分点",
                   f"近 7 日自身涨跌幅为 {factor['trend_pct']:+.2f}%"]
        if metrics["funding_rate_pct"] is not None:
            reasons.append(f"资金费率 {metrics['funding_rate_pct']:+.4f}%，可参考当前合约拥挤程度")
        target = reserves if reserve else picks
        target.append({"symbol": symbol, "direction": direction, "calibrated_confidence": view["calibrated_confidence"],
                      "composite_score": view["composite_score"], "reference_price": price,
                      "invalidation": {"price": invalidation, "rule_zh": "以 4 小时平均真实波幅的两倍估算失效位"},
                      "reasons_zh": reasons, "volatility_advice_zh": "波动偏大，考虑缩小仓位" if offset >= 0.04
                      else "按失效位预先设定可承受亏损", "metrics": metrics})
        if reserve:
            reserves[-1]["reserve"] = True
        else:
            view.update(selected=True, filter_note_zh="入选精选")
    return picks + reserves, list(views.values())
