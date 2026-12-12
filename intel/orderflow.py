import asyncio
from decimal import Decimal as D
from time import time

from intel.data_pipeline import DataPipeline


def measure(book, trades, contracts=None, side=None):
    bids, asks = ([(D(x[0]), D(x[1])) for x in book[k]] for k in ("bids", "asks"))
    if not bids or not asks:
        return {}
    mid = (bids[0][0] + asks[0][0]) / 2
    bid, ask = sum(x[1] for x in bids), sum(x[1] for x in asks)
    cvd = sum((D(t["sz"]) * (1 if t["side"] == "buy" else -1) for t in trades), D(0))
    data = dict(bid_depth=str(bid), ask_depth=str(ask), imbalance=str((bid - ask) / (bid + ask)),
                spread_bps=str((asks[0][0] - bids[0][0]) * 10000 / mid),
                cvd_contracts=str(cvd) if trades else None, prints=len(trades), timestamp=int(book["ts"]) / 1000)
    if contracts:
        rest, value = contracts, D(0)
        for px, size in (asks if side == "long" else bids):
            taken = min(size, rest)
            rest -= taken
            value += taken * px
            if rest == 0:
                break
        data.update(fill_ratio=str(1 - rest / contracts), slippage_bps=None if rest else
                    str(abs(value / contracts / mid - 1) * 10000))
    return data


async def orderflow(http, symbol, contracts=None, side=None):
    client = DataPipeline(http)
    request = client.okx("market/books", instId=symbol, sz=50)
    if contracts:
        books, trades = await request, []
    else:
        books, trades = await asyncio.gather(request, client.okx("market/trades", instId=symbol, limit=100))
    if not books or time() - int(books[0]["ts"]) / 1000 > 10:
        return {}
    return measure(books[0], trades, contracts, side)
