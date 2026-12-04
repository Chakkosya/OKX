from datetime import datetime
from statistics import mean
from uuid import uuid4

from intel.config import utc_iso
from intel.data_pipeline import align_closed_series
from intel.universe import BTC, DAY


def record_scan(records: list[dict], context: dict, now: float) -> None:
    if context["action_bias"] == "SIGNAL":
        records.extend({"id": uuid4().hex, "timestamp": utc_iso(now), "event_type": "SIGNAL",
                        "symbol": item["symbol"], "direction": item["direction"],
                        "entry_price": item["reference_price"], "calibrated_confidence": item["calibrated_confidence"],
                        "return_24h_pct": None, "return_72h_pct": None}
                       for item in context["top_candidates"])
    else:
        records.append({"id": uuid4().hex, "timestamp": utc_iso(now), "event_type": "NO_TRADE", "symbol": BTC,
                        "direction": None, "entry_price": context["global_regime"]["btc_price"],
                        "halt_reasons": context["risk_gate"]["halt_reasons"], "avoidance_correct": None})


def settle_records(records: list[dict], prices: dict[str, float], btc_bars: list, now: float,
                   price_timestamps: dict[str, float] | None = None) -> None:
    for record in records:
        start = datetime.fromisoformat(record["timestamp"]).timestamp()
        if now - start < DAY:
            continue
        if record["event_type"] == "SIGNAL":
            current = prices.get(record["symbol"])
            if current is None:
                continue
            quote_at = now if price_timestamps is None else price_timestamps[record["symbol"]]
            side = 1 if record["direction"] == "LONG" else -1
            for hours in (24, 72):
                key = f"return_{hours}h_pct"
                if quote_at - start >= hours * 3600 and record.get(key) is None:
                    record[key] = side * (current / record["entry_price"] - 1) * 100
                    record[f"settled_{hours}h_at"] = utc_iso(quote_at)
            continue
        if record.get("avoidance_correct") is not None:
            continue
        path = [bar for bar in align_closed_series(btc_bars, start + DAY) if bar.open_ts >= start]
        if not path:
            continue
        peak = record.get("entry_price") or path[0].open
        high_risk = False
        for bar in path:
            # Check the low against peaks known before the bar. Intrabar high/low order is unknown.
            high_risk |= (peak - bar.low) / peak > 0.025 or (bar.high - bar.low) / bar.open > 0.05
            peak = max(peak, bar.high)
        if high_risk or sum(bar.close_ts - bar.open_ts for bar in path) >= 23 * 3600:
            record["avoidance_correct"] = high_risk


def tracker_view(records: list[dict]) -> dict:
    signals = [row for row in records if row["event_type"] == "SIGNAL"]
    avoidance = [row.get("avoidance_correct") for row in records if row["event_type"] == "NO_TRADE"]
    confirmed = [result for result in avoidance if result is not None]
    summary = {"total_signals": len(signals), "no_trade_count": len(avoidance),
               "avoidance_accuracy_pct": mean(confirmed) * 100 if confirmed else None}
    payouts = []
    for hours in (24, 72):
        key = f"return_{hours}h_pct"
        settled = [row for row in signals if row.get(key) is not None]
        returns = [row[key] for row in settled]
        summary.update({f"settled_{hours}h": len(settled), f"win_rate_{hours}h": mean(r > 0 for r in returns) * 100
                        if returns else None, f"avg_return_{hours}h_pct": mean(returns) if returns else None})
        payouts.extend((row[f"settled_{hours}h_at"], hours, row[key]) for row in settled)
    cumulative = {24: 1.0, 72: 1.0}
    equity = {}
    for timestamp, hours, value in sorted(payouts):
        cumulative[hours] *= max(0, 1 + value / 100)
        equity[timestamp] = {"timestamp": timestamp, **{f"cumulative_{period}h_pct": (v - 1) * 100
                                                        for period, v in cumulative.items()}}
    return {"summary": summary, "equity_curve": list(equity.values()), "records": list(reversed(records))}
