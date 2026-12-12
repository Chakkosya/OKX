import asyncio
import json
import time
from decimal import Decimal as D

import httpx

from backend.okx.client import OkxRestClient
from backend.plan_engine import TradePlanEngine
from backend.runtime import Runtime
from backend.trading import TradingService
from plan_cases import SOL, STRESS, intel, plan


def test_demo_partial_ioc_protection_and_confirmed_shutdown(settings):
    qty = D(0)
    orders, stops = {}, {}
    reductions = []

    def exchange(request):
        nonlocal qty
        assert request.headers["x-simulated-trading"] == "1"
        path = request.url.path.removeprefix("/api/v5/")
        if path.startswith(("account/", "trade/")):
            assert request.headers["OK-ACCESS-SIGN"]
        params = request.url.params
        body = json.loads(request.content) if request.content else None
        rows = []
        if path == "account/balance":
            rows = [dict(details=[dict(ccy="USDT", eq="20000", availBal="19000")])]
        elif path == "public/instruments":
            rows = [dict(instId=SOL, tickSz=".01", lotSz=".1", minSz=".1", ctVal=".1", ctValCcy="SOL")]
        elif path == "public/mark-price":
            assert "OK-ACCESS-SIGN" not in request.headers
            rows = [dict(instId=SOL, markPx="100", ts=str(int(time.time() * 1000)))]
        elif path == "account/positions":
            if qty:
                rows = [dict(instId=SOL, pos=str(qty), avgPx="100", markPx="100", lever="2", margin="50",
                             mgnMode="isolated", posSide="net", posId="41")]
        elif path == "account/set-leverage":
            assert body == dict(instId=SOL, lever="2", mgnMode="isolated")
        elif path == "trade/order" and request.method == "POST":
            assert body["posSide"] == "net" and body["tdMode"] == "isolated"
            if body["reduceOnly"]:
                assert body["side"] == "sell" and D(body["sz"]) == qty
                assert any(D(stop["sz"]) >= qty for stop in stops.values())
                reductions.append(qty)
                fill = qty if len(reductions) == 2 else D(1)
                qty -= fill
            else:
                assert body["side"] == "buy" and body["ordType"] == "ioc"
                attached = body["attachAlgoOrds"][0]
                assert attached["slTriggerPxType"] == "mark" and D(attached["slTriggerPx"]) == 95
                fill = D(body["sz"]) - D(".1")
                qty = fill
            order = dict(**body, ordId=str(len(orders) + 1), accFillSz=str(fill), avgPx="100",
                         state="filled" if fill == D(body["sz"]) else "canceled")
            orders[body["clOrdId"]] = order
            rows = [dict(ordId=order["ordId"])]
        elif path == "trade/order":
            rows = [orders[params["clOrdId"]]]
        elif path == "trade/orders-algo-pending":
            rows = [s for s in stops.values() if s["ordType"] == params["ordType"]]
        elif path == "trade/order-algo":
            assert body["reduceOnly"] and D(body["sz"]) == qty
            stops["1"] = dict(**body, algoId="1")
            rows = [dict(algoId="1")]
        elif path == "trade/cancel-algos":
            assert qty == 0
            for item in body:
                del stops[item["algoId"]]
        elif path == "market/ticker":
            rows = [dict(bidPx="99", askPx="101")]
        elif path == "account/positions-history":
            rows = [dict(posId="41", uTime=str(int(time.time() * 1000)), type="2", realizedPnl="-1",
                         fee="-1", closeAvgPx="100", fundingFee="0")]
        else:
            assert path == "trade/orders-pending"
        return httpx.Response(200, json=dict(code="0", data=rows))

    async def depth(symbol, contracts, direction):
        assert symbol == SOL and contracts > 0 and direction == "long"
        return {"slippage_bps": "1"}

    async def scenario():
        raw = intel()
        t = TradingService(settings, intel_context=lambda: raw)
        async with httpx.AsyncClient(base_url="https://openapi.okx.com", transport=httpx.MockTransport(exchange)) as http:
            t.exchange = OkxRestClient(settings, http)
            t.engine = TradePlanEngine(t)
            t.depth = depth
            t.store.state.ai.execution_mode = "auto"
            t.raw = raw
            await Runtime(t, None, None).rest_marks()
            assert t.marks[SOL] == 100 and t.quote_times[SOL]
            await t.engine.submit(dict(plan=plan(), stress=STRESS, replay={}), True, raw)
            await t.cycle()
            p = t.active[0]
            assert t.mode == "okx_demo" and p["status"] == "ACTIVE"
            assert D(p["legs"][0]["filled_contracts"]) == D(p["protected_size"]) == qty
            assert t.account.positions[SOL].base_size == qty * D(".1")
            t.engine.begin_stop()
            await t.cycle()
            assert t.engine.control == "STOP_CLOSING" and qty and stops
            t.engine = TradePlanEngine(t)
            await t.cycle()
            assert t.engine.control == "STOPPED" and not qty and not stops
            assert reductions[1] == reductions[0] - 1
            assert t.trades[0]["net_pnl_usdt"] == "-1" and t.trades[0]["exit_reason"] == "stop_and_close"

    asyncio.run(scenario())
