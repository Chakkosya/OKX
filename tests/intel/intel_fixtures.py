from datetime import UTC, datetime
from math import sin

import httpx
import pytest

from intel.config import IntelStore, utc_iso
from intel.data_pipeline import FOUR_HOURS, Bar
from intel.service import IntelService
from intel.universe import BTC, DAY

NOW = datetime(2026, 12, 5, 12, tzinfo=UTC).timestamp()
ETH = "ETH-USDT-SWAP"
SOL = "SOL-USDT-SWAP"


def bars_until(end, *, count=80, step=FOUR_HOURS, trend=0.002, volatility=0.002):
    bars = []
    previous = 100
    for index in range(count):
        timestamp = end - (count - index - 1) * step
        price = previous * (1 + trend + volatility * sin(index * 1.53))
        bars.append(Bar(timestamp - step, timestamp, previous, max(previous, price) * 1.001,
                        min(previous, price) * 0.999, price, 50_000_000))
        previous = price
    return bars


@pytest.fixture
def clock():
    return [NOW]


@pytest.fixture
def exchange_feed(clock, monkeypatch):
    monkeypatch.setattr("intel.data_pipeline.time", lambda: clock[0])
    requests = []
    flags = {"bad_tickers": False, "stale": False, "depeg": False, "etf_degraded": True, "news": False}
    symbols = [BTC, ETH, SOL, "USDC-USDT-SWAP", "ABC3L-USDT-SWAP", "NEW-USDT-SWAP", "SMALL-USDT-SWAP",
               "SP500-USDT-SWAP"]

    def handler(request):
        requests.append(request)
        now = clock[0]
        path = request.url.path
        params = request.url.params
        symbol = params.get("instId", BTC)
        ts = int(now * 1000)
        if request.method == "POST":
            return httpx.Response(200, json={"ok": True, "code": 0, "errcode": 0})
        if request.url.host == "api.alternative.me":
            return httpx.Response(200, json={"data": [{"timestamp": str(int(now - DAY)), "value": "60"}]})
        if request.url.host == "farside.co.uk":
            if flags["etf_degraded"]:
                return httpx.Response(404)
            return httpx.Response(200, text="<table><tr><td>04 Dec 2026</td><td>(123.5)</td></tr></table>")
        if not path.startswith("/api/v5/"):
            title = "Exchange halted withdrawals after a hack" if flags["news"] else "Daily prices"
            feed = f"<rss><channel><item><title>{title}</title><pubDate>{utc_iso(now-60)}</pubDate></item></channel></rss>"
            return httpx.Response(200, text=feed)
        if path.endswith("/instruments"):
            data = [{"instId": item, "state": "live", "settleCcy": "USDT", "instCategory": "3" if "SP500" in item else "1",
                     "listTime": str(int((now - DAY * (20 if item.startswith("NEW") else 500)) * 1000))}
                    for item in symbols]
        elif path.endswith("/tickers"):
            if flags["bad_tickers"]:
                return httpx.Response(404)
            timestamp = ts - (6000 * 1000 if flags["stale"] else 1000)
            data = [{"instId": item, "last": "125", "ts": str(timestamp)} for item in symbols]
        elif path.endswith("/ticker"):
            price = "0.993" if flags["depeg"] and symbol == "USDT-USD" else "1.0"
            data = [{"instId": symbol, "last": price, "ts": str(ts - 1000)}]
        elif path.endswith("/candles"):
            step = {"4H": FOUR_HOURS, "1Dutc": DAY, "1H": 3600, "15m": 900}[params["bar"]]
            series = bars_until(int(now // step) * step, count=int(params["limit"]), step=step,
                                trend=0.012 if step == DAY else
                                0.006 if symbol in (ETH, SOL) and step == FOUR_HOURS else 0.002)
            scaling = 1.0
            if step == DAY and symbol == BTC:
                intraday = bars_until(int(now // FOUR_HOURS) * FOUR_HOURS, count=260)
                matching = next(bar for bar in intraday if bar.close_ts == series[-1].close_ts)
                scaling = matching.close / series[-1].close
            data = [[str(int(bar.open_ts * 1000)), *map(str, (bar.open * scaling, bar.high * scaling,
                                                            bar.low * scaling, bar.close * scaling)),
                     "10", "20", str(1_000_000 if symbol.startswith("SMALL") else bar.quote_volume), "1"]
                    for bar in reversed(series)]
        elif path.endswith("/funding-rate-history"):
            last = int(now // 28800) * 28800
            data = [{"fundingTime": str((last - index * 28800) * 1000), "realizedRate": "0.0001"}
                    for index in range(100)]
        elif path.endswith("/funding-rate"):
            data = [{"fundingRate": "0.0002", "fundingTime": str(ts + 3600 * 1000), "ts": str(ts)}]
        elif path.endswith("/open-interest"):
            data = [{"instId": item, "oi": "110", "ts": str(ts)} for item in symbols]
        elif path.endswith("/open-interest-history"):
            data = [[str(ts - hour * 3600 * 1000), str(110 - hour / 2), "1", "100"] for hour in range(100)]
        elif path.endswith("/mark-price-candles"):
            end = int(now // 3600) * 3600
            data = [[str((end - (hour + 1) * 3600) * 1000), "100", "100", "100", "100", "1"] for hour in range(100)]
        else:
            raise AssertionError(path)
        return httpx.Response(200, json={"code": "0", "data": data})

    return httpx.MockTransport(handler), flags, requests


@pytest.fixture
def intel_service(tmp_path, clock, exchange_feed):
    return IntelService(IntelStore(tmp_path / "intel"), clock=lambda: clock[0], transport=exchange_feed[0])
