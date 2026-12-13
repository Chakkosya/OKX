import asyncio
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from math import isfinite
from time import time
from typing import Any

import httpx

from intel.config import IntelConfig
from intel.universe import BTC, DAY, build_universe

FOUR_HOURS = 14400
OKX_REQUEST_SPACING = {"market/candles": 0.055, "market/mark-price-candles": 0.105}


@dataclass(frozen=True)
class Bar:
    open_ts: float
    close_ts: float
    open: float
    high: float
    low: float
    close: float
    quote_volume: float = 0
    confirm: str = "1"


@dataclass(frozen=True)
class Observation:
    timestamp: float
    value: float


def align_closed_series(bars: list[Bar], as_of_ts: float) -> list[Bar]:
    closed = {bar.close_ts: bar for bar in bars if bar.confirm == "1" and bar.close_ts <= as_of_ts}
    return sorted(closed.values(), key=lambda bar: bar.close_ts)


def align_observations(values: list[Observation], as_of_ts: float) -> list[Observation]:
    observed = {item.timestamp: item for item in values if item.timestamp <= as_of_ts}
    return sorted(observed.values(), key=lambda item: item.timestamp)


def number(value) -> float:
    result = float(value)
    if not isfinite(result):
        raise ValueError("non-finite market value")
    return result


@dataclass
class Market:
    bars_4h: dict[str, list[Bar]] = field(default_factory=dict)
    intraday: dict = field(default_factory=dict)
    daily: dict[str, list[Bar]] = field(default_factory=dict)
    btc_daily: list[Bar] = field(default_factory=list)
    funding: dict[str, list[Observation]] = field(default_factory=dict)
    funding_live: dict[str, Observation] = field(default_factory=dict)
    open_interest: dict[str, list[Observation]] = field(default_factory=dict)
    prices: dict[str, float] = field(default_factory=dict)
    price_timestamps: dict[str, float] = field(default_factory=dict)
    scanned_count: int = 0
    core_gaps: list[str] = field(default_factory=list)
    all_oi: dict = field(default_factory=dict)
    universe: list[dict] = field(default_factory=list)
    fear_greed: list[Observation] = field(default_factory=list)
    etf: dict = field(default_factory=lambda: empty_etf())
    market_timestamp: float | None = None
    core_market_failed: bool = True
    degraded_sources: list[str] = field(default_factory=list)
    as_of: float | None = None

    def freshness(self, config: IntelConfig, now: float) -> tuple[float | None, bool]:
        return data_freshness(self.market_timestamp, self.core_market_failed, config, now)


def data_freshness(timestamp: float | None, core_market_failed: bool,
                   config: IntelConfig, now: float) -> tuple[float | None, bool]:
    age = None if timestamp is None else max(0, now - timestamp)
    return age, age is not None and age <= config.data_freshness_max_age_seconds and not core_market_failed


class TableRows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows: list[list[str]] = []
        self.row: list[str] | None = None
        self.cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs):
        if tag == "tr":
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []

    def handle_data(self, data: str):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag: str):
        if tag in ("td", "th") and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None
            self.cell = None


def parse_etf_table(html: str, as_of_ts: float) -> dict[str, float]:
    parser = TableRows()
    parser.feed(html)
    cutoff = datetime.fromtimestamp(as_of_ts, UTC).date()
    result = {}
    for row in parser.rows:
        if len(row) < 2:
            continue
        try:
            date = datetime.strptime(row[0], "%d %b %Y").date()
            value = number(row[-1].replace(",", "").replace("(", "-").replace(")", "").replace("−", "-"))
        except ValueError:
            continue
        # Farside publishes after the US session. Date-only rows become usable on the next UTC day.
        if cutoff - timedelta(days=7) <= date < cutoff:
            result[date.isoformat()] = value
    return result


def empty_etf() -> dict:
    return {"status": "degraded", "btc_net_flow_musd_7d": None, "eth_net_flow_musd_7d": None,
            "trend_label_zh": "ETF 流向暂不可用", "daily": []}


class DataPipeline:
    def __init__(self, http: httpx.AsyncClient, *, okx_url: str | None = None):
        self.http = http
        self.okx_url = (okx_url or os.getenv("INTEL_OKX_BASE_URL", "https://www.okx.com")).rstrip("/")
        self.limit = asyncio.Semaphore(8)
        self.next_request: dict[str, float] = {}

    async def get(self, url: str, params=None, *, follow_redirects: bool | None = None) -> httpx.Response | None:
        for attempt in range(2):
            try:
                async with self.limit:
                    if follow_redirects is None:
                        response = await self.http.get(url, params=params)
                    else:
                        response = await self.http.get(url, params=params, follow_redirects=follow_redirects)
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500 and exc.response.status_code != 429:
                    break
            except (httpx.RequestError, httpx.InvalidURL):
                pass
            if attempt == 0:
                await asyncio.sleep(0.2)
        return None

    async def json(self, url: str, params=None, *, follow_redirects: bool | None = None) -> Any:
        response = await self.get(url, params, follow_redirects=follow_redirects)
        if response is not None:
            try:
                return response.json()
            except ValueError:
                pass
        return None

    async def okx(self, path: str, **params) -> list:
        for attempt in range(2):
            spacing = OKX_REQUEST_SPACING.get(path)
            if spacing:
                now = asyncio.get_running_loop().time()
                slot = max(self.next_request.get(path, now), now)
                self.next_request[path] = slot + spacing
                if slot > now:
                    await asyncio.sleep(slot - now)
            data = await self.json(self.okx_url + "/api/v5/" + path, params)
            if not isinstance(data, dict):
                break
            if data.get("code") == "0" and isinstance(data.get("data"), list):
                return data["data"]
            if data.get("code") != "50011" or attempt:
                break
            await asyncio.sleep(1)
        return []

    async def candles(self, symbol: str, interval: str, count: int, *, as_of: float | None = None) -> list[Bar]:
        rows = await self.okx("market/candles", instId=symbol, bar=interval, limit=count)
        duration = {"4H": FOUR_HOURS, "1Dutc": DAY, "1H": 3600, "15m": 900}[interval]
        bars = []
        for row in rows:
            try:
                start = number(row[0]) / 1000
                bar = Bar(start, start + duration, *map(number, row[1:5]), number(row[7]), str(row[8]))
                if min(bar.open, bar.high, bar.low, bar.close) > 0:
                    bars.append(bar)
            except (ValueError, TypeError, IndexError):
                continue
        return align_closed_series(bars, float("inf") if as_of is None else as_of)

    async def fear_greed(self, as_of: float) -> list[Observation]:
        data = await self.json("https://api.alternative.me/fng/", {"limit": 7})
        return observations(data.get("data", []) if isinstance(data, dict) else [], "timestamp", "value", as_of, 1)

    async def etf(self, as_of: float) -> dict:
        responses = await asyncio.gather(*(self.get(f"https://farside.co.uk/{symbol}/") for symbol in ("BTC", "ETH")))
        btc, eth = [parse_etf_table(response.text, as_of) if response is not None else {} for response in responses]
        return {
            "status": "ok" if btc and eth else "degraded",
            "btc_net_flow_musd_7d": sum(btc.values()) if btc else None,
            "eth_net_flow_musd_7d": sum(eth.values()) if eth else None,
            "trend_label_zh": ("BTC ETF 净流入" if sum(btc.values()) > 0 else "BTC ETF 净流出"
                               if sum(btc.values()) < 0 else "BTC ETF 净流向持平") if btc else "ETF 流向暂不可用",
            "daily": [{"date": date, "btc_musd": btc.get(date), "eth_musd": eth.get(date)}
                      for date in sorted(btc.keys() | eth.keys())],
        }

    async def spot_price(self, symbol: str, as_of: float | None, max_age: int) -> float | None:
        rows = await self.okx("market/ticker", instId=symbol)
        as_of = time() if as_of is None else as_of
        observed = observations(rows, "ts", "last", as_of)
        if observed and observed[-1].value > 0 and as_of - observed[-1].timestamp <= max_age:
            return observed[-1].value
        return None

    async def derivatives(self, symbol: str, as_of: float) -> tuple:
        current, history, oi = await asyncio.gather(
            self.okx("public/funding-rate", instId=symbol),
            self.funding_history(symbol, as_of),
            self.okx("rubik/stat/contracts/open-interest-history", instId=symbol, period="1H", limit=100),
        )
        current = observations(current, "ts", "fundingRate", as_of)
        interest = observations([{"ts": row[0], "oi": row[1]} for row in oi if len(row) >= 2], "ts", "oi", as_of)
        return current[-1] if current else None, history, interest

    async def funding_history(self, symbol: str, as_of: float) -> list[Observation]:
        history = await self.okx("public/funding-rate-history", instId=symbol, limit=100)
        return observations(history, "fundingTime", "realizedRate", as_of)

    async def funding_marks(self, symbol: str, as_of: float) -> dict[float, float]:
        rows = await self.okx("market/mark-price-candles", instId=symbol, bar="1H", limit=100)
        closed = [{"ts": row[0], "close": row[4]} for row in rows if len(row) >= 6 and row[5] == "1"]
        return {item.timestamp + 3600: item.value for item in observations(closed, "ts", "close", as_of - 3600)
                if item.value > 0}

    async def collect(self, config: IntelConfig, as_of: float | None = None) -> Market:
        live_cutoff = as_of is None
        as_of = time() if as_of is None else as_of
        instruments, tickers, open_interest, fear, etf = await asyncio.gather(
            self.okx("public/instruments", instType="SWAP"), self.okx("market/tickers", instType="SWAP"),
            self.okx("public/open-interest", instType="SWAP"), self.fear_greed(as_of), self.etf(as_of),
        )
        if live_cutoff:
            as_of = time()
        oi_values = {r["instId"]: float(r["oi"]) for r in open_interest if r.get("oi")}
        universe, daily = await build_universe(self, instruments, config, as_of, tickers=tickers,
                                                oi=oi_values, previous=getattr(self, "previous_oi", {}))
        symbols = list(dict.fromkeys([BTC, *(row["symbol"] for row in universe)]))
        bars, derivatives, daily_bars = await asyncio.gather(
            asyncio.gather(*(self.candles(symbol, "4H", 260, as_of=None if live_cutoff else as_of)
                             for symbol in symbols)),
            asyncio.gather(*(self.derivatives(symbol, float("inf") if live_cutoff else as_of) for symbol in symbols)),
            asyncio.gather(*(self.candles(symbol, "1Dutc", 260, as_of=as_of) for symbol in symbols)),
        )
        if live_cutoff:
            as_of = time()
        market = Market(universe=universe, all_oi=oi_values, scanned_count=len(instruments), fear_greed=fear, etf=etf, as_of=as_of)
        market.daily = dict(zip(symbols, daily_bars))
        market.btc_daily = align_closed_series(daily.get(BTC, []), as_of)
        oi_by_symbol = {row.get("instId"): row for row in open_interest}
        for symbol, series, (live, funding, oi) in zip(symbols, bars, derivatives):
            market.bars_4h[symbol] = align_closed_series(series, as_of)
            market.funding[symbol] = align_observations(funding, as_of)
            if live is not None and live.timestamp <= as_of:
                market.funding_live[symbol] = live
            market.open_interest[symbol] = align_observations(
                oi + observations([oi_by_symbol.get(symbol, {})], "ts", "oi", as_of), as_of,
            )
        for ticker in tickers:
            records = observations([ticker], "ts", "last", as_of)
            if records and records[0].value > 0:
                record = records[0]
                if as_of - record.timestamp <= config.data_freshness_max_age_seconds:
                    market.prices[ticker["instId"]] = record.value
                    market.price_timestamps[ticker["instId"]] = record.timestamp
                if ticker["instId"] == BTC:
                    market.market_timestamp = record.timestamp
        btc_bars = market.bars_4h[BTC]
        if not instruments:
            market.core_gaps.append("OKX 未返回永续合约清单")
        if market.market_timestamp is None:
            market.core_gaps.append("未获取 BTC 最新成交时间")
        if len(btc_bars) < 43:
            market.core_gaps.append(f"BTC 4H 已收盘 K 线仅 {len(btc_bars)}/43 根")
        elif btc_bars[-1].close_ts != int(as_of // FOUR_HOURS) * FOUR_HOURS:
            market.core_gaps.append("BTC 4H 缺最新收盘 K 线")
        if len(market.btc_daily) < 7:
            market.core_gaps.append(f"BTC 日线仅 {len(market.btc_daily)}/7 根")
        elif market.btc_daily[-1].close_ts != int(as_of // DAY) * DAY:
            market.core_gaps.append("BTC 日线缺最新收盘 K 线")
        market.core_market_failed = bool(market.core_gaps)
        if market.core_market_failed or not all(bars) or not all(daily.values()) or not all(daily_bars):
            market.degraded_sources.append("okx_market")
        if any(not market.funding[symbol] or not market.open_interest[symbol] for symbol in symbols):
            market.degraded_sources.append("okx_derivatives")
        if not fear:
            market.degraded_sources.append("alternative_fng")
        if etf["status"] == "degraded":
            market.degraded_sources.append("etf_farside")
        return market


def observations(rows: list, time_key: str, value_key: str, as_of: float,
                 divisor: int = 1000) -> list[Observation]:
    values = []
    for row in rows:
        try:
            values.append(Observation(number(row[time_key]) / divisor, number(row[value_key])))
        except (TypeError, ValueError, KeyError):
            continue
    return align_observations(values, as_of)
