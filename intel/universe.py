import asyncio
from statistics import mean

from intel.config import IntelConfig

BTC = "BTC-USDT-SWAP"
DAY = 86400
STABLECOINS = frozenset(
    "USDT USDC DAI FDUSD TUSD USDE USDS USDG USD1 USDP PYUSD GUSD USDD FRAX LUSD UST USTC BUSD USDJ USDTB".split()
)


def eligible_symbol(instrument: dict, config: IntelConfig, as_of: float) -> bool:
    symbol = instrument["instId"]
    base = symbol.split("-")[0]
    listed = int(instrument.get("listTime") or 0) / 1000
    expires = int(instrument.get("expTime") or 0) / 1000
    return (
        symbol.endswith("-USDT-SWAP")
        and instrument.get("state", "live") == "live"
        and instrument.get("settleCcy", "USDT") == "USDT"
        and base not in STABLECOINS
        and not base.endswith(("2L", "2S", "3L", "3S", "5L", "5S", "INDEX"))
        and instrument.get("instCategory", "") in ("", "1")
        and 0 < listed <= as_of - config.min_listing_days * DAY
        and (not expires or expires > as_of)
    )


def rank_universe(rows: list[dict], config: IntelConfig) -> list[dict]:
    eligible = sorted(
        (row for row in rows if row["symbol"] != BTC
         and row["avg_daily_volume_musd"] >= config.min_avg_daily_volume_musd),
        key=lambda row: (-row["avg_daily_volume_musd"], row["symbol"]),
    )
    btc = next((row for row in rows if row["symbol"] == BTC), {"symbol": BTC, "avg_daily_volume_musd": 0})
    return [btc, *eligible[:config.universe_size - 1]]


async def build_universe(client, instruments: list[dict], config: IntelConfig, as_of: float):
    symbols = [BTC, *(item["instId"] for item in instruments
                      if item["instId"] != BTC and eligible_symbol(item, config, as_of))]
    daily = await asyncio.gather(*(client.candles(symbol, "1Dutc", 45 if symbol == BTC else 8, as_of=as_of)
                                   for symbol in symbols))
    rows = [
        {"symbol": symbol, "avg_daily_volume_musd": mean(bar.quote_volume for bar in bars[-7:]) / 1e6}
        for symbol, bars in zip(symbols, daily)
        if len(bars) >= 7 and bars[-7].close_ts == int(as_of // DAY) * DAY - 6 * DAY
    ]
    return rank_universe(rows, config), dict(zip(symbols, daily))
