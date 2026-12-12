from decimal import Decimal as D
from statistics import mean


def indicators(bars, price):
    closes = [D(str(bar.close)) for bar in bars]
    output = {}
    for period in (20, 50, 200):
        ema = None
        if len(closes) >= period:
            ema = mean(closes[:period])
            for value in closes[period:]:
                ema += (value - ema) * 2 / (period + 1)
        output[f"ema{period}"] = str(ema) if ema else None
        output[f"deviation_ema{period}_pct"] = str((price / ema - 1) * 100) if ema and price else None
    rsi = atr = None
    if len(closes) >= 15:
        moves = [b - a for a, b in zip(closes, closes[1:])]
        ranges = [max(D(str(bar.high)), prev) - min(D(str(bar.low)), prev)
                  for prev, bar in zip(closes, bars[1:])]
        def average(values):
            result = mean(values[:14])
            for item in values[14:]:
                result = (13 * result + item) / 14
            return result
        gains = average([max(move, D(0)) for move in moves])
        losses = average([max(-move, D(0)) for move in moves])
        rsi = 100 * gains / (gains + losses) if gains + losses else D(50)
        atr = average(ranges)
    output.update(rsi14=str(rsi) if rsi is not None else None, atr14=str(atr) if atr is not None else None,
                  atr_pct=str(100 * atr / price) if atr and price else None)
    return output


def snapshot(market, row, daily):
    symbol = row["symbol"]
    bars = market.bars_4h.get(symbol, [])
    price = D(str(market.prices[symbol])) if symbol in market.prices else None
    metrics = row.get("metrics") or {}
    rate = metrics.get("funding_rate_pct")
    funding = market.funding.get(symbol, [])
    interval = (funding[-1].timestamp - funding[-2].timestamp) / 3600 if len(funding) > 1 else None
    four = indicators(bars, price)
    data = {k: row.get(k) for k in ("calibrated_confidence", "direction", "avg_daily_volume_musd", "volume_multiple", "change_24h_pct", "relative_day_pct", "oi_since_scan_pct")}
    data.update(price=str(price) if price else None, h4=four, daily=indicators(daily, price),
                atr_pct_4h=four["atr_pct"], rs_vs_btc_7d=metrics.get("rs_vs_btc_7d"),
                oi_change_24h_pct=metrics.get("oi_change_24h_pct"), funding_rate_pct=rate,
                funding_interval_hours=interval,
                next_funding_time=funding[-1].timestamp + interval * 3600 if interval else None, returns_4h=[str(D(str(b.close)) / D(str(a.close)) - 1)
                    for a, b in zip(bars[-43:-1], bars[-43:][1:]) if a.close_ts == b.open_ts],
                volume_spike_4h=len(bars) >= 21 and bars[-1].quote_volume > 2 * mean(b.quote_volume for b in bars[-21:-1]),
                bar_time=bars[-1].close_ts if bars else None)
    if len(bars) >= 43:
        prior = bars[-43:-1]
        data["failed_breakout"] = ("up" if bars[-1].high > max(b.high for b in prior) >= bars[-1].close else
                                    "down" if bars[-1].low < min(b.low for b in prior) <= bars[-1].close else None)
    for hours in (24, 48):
        cost = D(str(rate)) * hours / D(str(interval)) if interval and rate is not None else None
        data[f"funding_cost_{hours}h_pct_long"] = str(cost) if cost is not None else None
        data[f"funding_cost_{hours}h_pct_short"] = str(-cost) if cost is not None else None
    for days in (7, 30):
        sample = bars[-days * 6:] if len(bars) >= days * 6 else []
        data[f"support_{days}d"] = str(min(b.low for b in sample)) if sample else None
        data[f"resistance_{days}d"] = str(max(b.high for b in sample)) if sample else None
        data[f"swing_high_{days}d"] = next((str(b.high) for a, b, c in reversed(list(zip(sample, sample[1:], sample[2:])))
                                               if a.high < b.high > c.high), None)
        data[f"swing_low_{days}d"] = next((str(b.low) for a, b, c in reversed(list(zip(sample, sample[1:], sample[2:])))
                                              if a.low > b.low < c.low), None)
    return data
