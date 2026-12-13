import asyncio
import re
from statistics import mean

from intel.config import IntelConfig

BTC = "BTC-USDT-SWAP"
MAJORS = {BTC, "ETH-USDT-SWAP"}
DAY = 86400
STABLECOINS = frozenset(
    "USDT USDC DAI FDUSD TUSD USDE USDS USDG USD1 USDP PYUSD GUSD USDD FRAX LUSD UST USTC BUSD USDJ USDTB".split()
)


def valid_swap(symbol: str) -> bool:
    base = symbol.split("-")[0]
    return (bool(re.fullmatch(r"[A-Z0-9]+-USDT-SWAP", symbol)) and base not in STABLECOINS
            and not base.endswith(("2L", "2S", "3L", "3S", "5L", "5S", "INDEX")))


def whitelist(context: dict) -> set[str]:
    minimum = max(1, context.get("min_avg_daily_volume_musd", 20))
    return {row["symbol"] for row in context.get("universe", [])
            if valid_swap(row["symbol"]) and row["avg_daily_volume_musd"] >= minimum}


def eligible_symbol(instrument: dict, config: IntelConfig, as_of: float) -> bool:
    symbol = instrument["instId"]
    listed = int(instrument.get("listTime") or 0) / 1000
    expires = int(instrument.get("expTime") or 0) / 1000
    return (
        valid_swap(symbol)
        and (not config.majors_only or symbol in config.major_symbols)
        and instrument.get("state", "live") == "live"
        and instrument.get("settleCcy", "USDT") == "USDT"
        and instrument.get("instCategory", "") in ("", "1")
        and 0 < listed <= as_of - config.min_listing_days * DAY
        and (not expires or expires > as_of)
    )


def rank_universe(rows: list[dict], config: IntelConfig) -> list[dict]:
    eligible = sorted(
        (row for row in rows if row["symbol"] != BTC
         and (not config.majors_only or row["symbol"] in config.major_symbols)
         and row["avg_daily_volume_musd"] >= config.min_avg_daily_volume_musd),
        key=lambda row: (-row["avg_daily_volume_musd"], row["symbol"]),
    )
    btc = next((row for row in rows if row["symbol"] == BTC), {"symbol": BTC, "avg_daily_volume_musd": 0})
    slots = config.universe_size - 1
    core = eligible[:slots * 2 // 3]
    movers = sorted(eligible[len(core):], key=lambda row: (
        -row.get("volume_multiple", 0), -abs(row.get("relative_day_pct") or 0), row["symbol"]))
    selected = movers[:(slots - len(core)) // 2]
    rest = sorted((r for r in movers if r not in selected), key=lambda r: (
        -abs(r.get("oi_since_scan_pct", 0) or 0), -abs(r.get("relative_day_pct") or 0), -r["avg_daily_volume_musd"]))
    include_btc = not config.majors_only or (
        BTC in config.major_symbols and btc["avg_daily_volume_musd"] >= config.min_avg_daily_volume_musd
        and btc in rows)
    return ([btc] if include_btc else []) + core + selected + rest[:slots - len(core) - len(selected)]


async def build_universe(client, instruments: list[dict], config: IntelConfig, as_of: float, *, tickers=(), oi=None, previous=None):
    symbols = [BTC, *(item["instId"] for item in instruments
                      if item["instId"] != BTC and eligible_symbol(item, config, as_of))]
    daily = await asyncio.gather(*(client.candles(symbol, "1Dutc", 45 if symbol == BTC else 8, as_of=as_of)
                                   for symbol in symbols))
    rows = [
        {"symbol": symbol, "avg_daily_volume_musd": mean(bar.quote_volume for bar in bars[-7:]) / 1e6}
        for symbol, bars in zip(symbols, daily)
        if len(bars) >= 7 and bars[-7].close_ts == int(as_of // DAY) * DAY - 6 * DAY
    ]
    quotes = {r["instId"]: r for r in tickers}
    histories = dict(zip(symbols, daily))

    def change(s):
        quote = quotes.get(s, {})
        start, last = float(quote.get("open24h") or 0), float(quote.get("last") or 0)
        return (last / start - 1) * 100 if start and last else None

    btc_move = change(BTC)
    for row in rows:
        s = row["symbol"]
        bars = histories[s]
        normal = mean(b.quote_volume for b in bars[-7:-1])
        now_oi, prev = (oi or {}).get(s), (previous or {}).get(s)
        move = change(s)
        row.update(change_24h_pct=move, volume_multiple=bars[-1].quote_volume / normal if normal else 0,
                   relative_day_pct=move - btc_move if move is not None and btc_move is not None else None,
                   oi_since_scan_pct=(now_oi / prev - 1) * 100 if now_oi and prev else None)
    if config.majors_only and not any(i["instId"] == BTC and eligible_symbol(i, config, as_of) for i in instruments):
        rows = [row for row in rows if row["symbol"] != BTC]
    return rank_universe(rows, config), histories
