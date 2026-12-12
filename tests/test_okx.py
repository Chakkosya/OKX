import asyncio
import base64
import hmac
import json
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.main import create_app
from backend.okx.client import OkxRestClient
from backend.okx.models import OrderRequest, TradingError
from backend.okx.models import InstrumentRules
from backend.trading import TradingService

from conftest import KEY, PASSPHRASE, SECRET


BTC = "BTC-USDT-SWAP"
SOL = "SOL-USDT-SWAP"


def setup_rules(okx):
    import time
    okx.allowed = {BTC}
    okx.instrument_rules[BTC] = InstrumentRules(*map(Decimal, ["0.1", "0.01", "0.01", "0.01"]), "BTC")
    okx.rules_at = time.monotonic()


def entry():
    return OrderRequest(instrument=BTC, side="buy", size="1", price="99000", stop="95000")


def test_swap_signed_endpoints_and_dynamic_contracts(settings):
    sent = []
    def transport(request):
        path = request.url.path
        assert request.headers["x-simulated-trading"] == "1"
        if "/public/" in path or "/market/" in path:
            assert "OK-ACCESS-SIGN" not in request.headers
        else:
            assert request.headers["OK-ACCESS-KEY"] == KEY
            assert request.headers["OK-ACCESS-PASSPHRASE"] == PASSPHRASE
            ts = request.headers["OK-ACCESS-TIMESTAMP"]
            raw = f"{ts}{request.method}{request.url.raw_path.decode()}{request.content.decode()}".encode()
            assert request.headers["OK-ACCESS-SIGN"] == base64.b64encode(hmac.digest(SECRET.encode(), raw, "sha256")).decode()
        if path.endswith("trade-fee"):
            assert request.url.params["instType"] == "SWAP"
            return reply([dict(feeGroup=[dict(groupId="1", taker="-0.00035"), dict(groupId="2", taker="-0.00065")])])
        if path.endswith("instruments"):
            assert request.url.params["instType"] == "SWAP"
            return reply([dict(instId=s, ctVal=v, groupId="1" if s == BTC else "2", ctValCcy=s.split("-")[0], tickSz="0.1", minSz="0.1", lotSz="0.1")
                          for s, v in [(BTC, "0.01"), (SOL, "10")]])
        if path.endswith("balance"):
            return reply([dict(details=[dict(ccy="USDT", availBal="500", eq="600")])])
        if path.endswith("positions"):
            assert request.url.params["instType"] == "SWAP"
            return reply([dict(instId=SOL, pos="-2", avgPx="110", markPx="100", lever="2", mgnMode="isolated",
                               posSide="net", fee="-1", fundingFee="0.5", upl="200")])
        if path.endswith("ticker"):
            return reply([dict(bidPx="97", askPx="103")])
        body = json.loads(request.content)
        sent.append(body)
        return reply([dict(ordId="123", algoId="456")])

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), base_url="https://openapi.okx.com") as http:
            okx = OkxRestClient(settings, http)
            account = await okx.account()
            pos = account.positions[SOL]
            assert account.equity == 600 and pos.side == "short" and pos.base_size == 20 and pos.costs == Decimal(".5")
            rule = await okx.rules(BTC)
            assert rule.taker_fee == Decimal(".00035") and pos.taker_fee == Decimal(".00065")
            assert rule.contracts(Decimal(".01234")) == Decimal("1.2")
            assert rule.base(Decimal("1.2")) == Decimal(".012")
            with pytest.raises(TradingError):
                await okx.place(entry())
            okx.allowed.add(BTC)
            await okx.set_leverage(BTC, 2)
            await okx.place(entry(), client_order_id="plan1")
            await okx.stop(pos, Decimal("115"), "stop1")
            await okx.reduce(pos, Decimal(2), "close1")
            assert sent[0]["mgnMode"] == "isolated" and sent[1]["tdMode"] == "isolated"
            assert sent[1]["clOrdId"] == "plan1" and sent[1]["attachAlgoOrds"][0]["slOrdPx"] == "-1"
            assert sent[2]["reduceOnly"] and sent[2]["slTriggerPx"] == "115"
            assert sent[3]["reduceOnly"] and sent[3]["ordType"] == "ioc" and sent[3]["px"] == "100.2"
    asyncio.run(exercise())


def test_okx_operation_rejection_masks_exchange_response(settings):
    async def exercise():
        transport = httpx.MockTransport(lambda _: httpx.Response(
            200, json={"code": "1", "data": [{"sCode": "50113", "sMsg": SECRET}]},
        ))
        async with httpx.AsyncClient(transport=transport, base_url="https://openapi.okx.com") as http:
            okx = OkxRestClient(settings, http)
            with pytest.raises(TradingError) as error:
                setup_rules(okx)
                await okx.place(entry())
            assert error.value.status == 502
            assert SECRET not in str(error.value)
    asyncio.run(exercise())


def test_live_requires_explicit_opt_in_without_making_network_requests(settings):
    app = create_app(settings.model_copy(update={"okx_execution_mode": "okx", "okx_simulated": False}))
    with pytest.raises(RuntimeError, match="OKX_ALLOW_LIVE"), TestClient(app):
        pass


def reply(data, code="0"):
    return httpx.Response(200, json={"code": code, "data": data, "msg": SECRET})


def order_row(**fields):
    return {
        "instId": BTC, "ordId": "123", "side": "buy", "ordType": "post_only", "sz": "0.01", "px": "99000",
        "state": "live", "accFillSz": "0", **fields,
    }


@pytest.mark.parametrize("accepted", [True, False])
def test_receipt_timeout_checks_id_before_resubmission(settings, accepted):
    def transport(request):
        if request.method == "POST":
            assert json.loads(request.content)["clOrdId"] == "id1"
            raise httpx.ReadTimeout("timeout")
        assert request.url.params["clOrdId"] == "id1"
        return reply([order_row(clOrdId="id1")]) if accepted else reply([], "51603")

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), base_url="https://openapi.okx.com") as http:
            okx = OkxRestClient(settings, http)
            setup_rules(okx)
            if accepted:
                assert (await okx.place(entry(), client_order_id="id1")).id == "123"
            else:
                with pytest.raises(TradingError):
                    await okx.place(entry(), client_order_id="id1")
    asyncio.run(exercise())


@pytest.mark.parametrize("balance", [[], [{"details": []}], [{"details": [{"ccy": "BTC", "cashBal": "NaN"}]}]])
def test_invalid_balance_does_not_record_zero_assets(settings, balance):
    def transport(request):
        if request.url.path.endswith("orders-pending"):
            return reply([])
        return reply(balance if request.url.path.endswith("balance") else [{"last": "100000"}])

    async def exercise():
        service = TradingService(settings)
        opening = await service.exchange.account()
        service.risk.observe(opening)
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), base_url="https://openapi.okx.com") as http:
            service.exchange = OkxRestClient(settings, http)
            with pytest.raises(TradingError) as error:
                await service.reconcile()
        assert error.value.status == 502 and SECRET not in str(error.value)
        assert service.risk.opening_equity == opening.equity
        assert not service.risk.daily_halt

    asyncio.run(exercise())


@pytest.mark.parametrize("operation, response", [
    ("open_orders", {"code": "0", "data": [order_row(state=SECRET)]}),
    ("open_orders", {"code": "0", "data": [order_row(ordId=None)]}),
    ("open_orders", {"code": "0", "data": [order_row(accFillSz="Infinity")]}),
    ("open_orders", {"code": "0", "data": [SECRET]}),
    ("open_orders", {"code": 0, "data": []}),
    ("open_orders", [SECRET]),
    ("place", {"code": "0", "data": []}),
    ("place", {"code": "0", "data": [{"ordId": ""}]}),
    ("rules", {"code": "0", "data": [{"lotSz": "0.00000001", "minSz": "0.00001"}]}),
])
def test_malformed_okx_response_is_redacted(settings, operation, response):
    async def exercise():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json=response))
        async with httpx.AsyncClient(transport=transport, base_url="https://openapi.okx.com") as http:
            client = OkxRestClient(settings, http)
            with pytest.raises(TradingError, match="OKX 响应格式异常") as error:
                if operation == "place":
                    setup_rules(client)
                    await client.place(entry())
                elif operation == "rules":
                    await client.rules(BTC)
                else:
                    await getattr(client, operation)()
            assert error.value.status == 502 and SECRET not in str(error.value)

    asyncio.run(exercise())


@pytest.mark.parametrize("final_book", [[], None])
def test_batch_cancel_uses_confirmed_book_even_when_batch_reports_failure(settings, final_book):
    pending = [order_row(ordId=str(number)) for number in range(21)]
    batches = []

    def transport(request):
        if request.url.path.endswith("orders-pending"):
            return reply(pending if not batches else final_book)
        batches.append(json.loads(request.content))
        return reply([{"sCode": "0" if len(batches) == 1 else "51400"}])

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), base_url="https://openapi.okx.com") as http:
            service = TradingService(settings)
            service.exchange = OkxRestClient(settings, http)
            if final_book is None:
                with pytest.raises(TradingError) as error:
                    await service.halt_and_cancel()
                assert error.value.status == 502 and SECRET not in str(error.value)
                assert service.cancel_pending
            else:
                assert await service.halt_and_cancel() == len(pending)
                assert not service.cancel_pending
            assert [len(batch) for batch in batches] == [20, 1]

    asyncio.run(exercise())


@pytest.mark.parametrize("lookup, status", [
    ([order_row(state="filled", accFillSz="0.01")], None),
    ([order_row()], 502),
    ([], 404),
    (None, 502),
])
def test_single_cancel_rejection_checks_order_state(settings, lookup, status):
    def transport(request):
        if request.method == "POST":
            return reply([{"sCode": "51400"}])
        assert request.url.params["ordId"] == "123"
        return reply(lookup)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), base_url="https://openapi.okx.com") as http:
            client = OkxRestClient(settings, http)
            if status is None:
                await client.cancel(BTC, "123")
            else:
                with pytest.raises(TradingError) as error:
                    await client.cancel(BTC, "123")
                assert error.value.status == status

    asyncio.run(exercise())


def test_open_orders_rejects_repeating_page(settings):
    requests = []

    def transport(request):
        requests.append(request.url.params.get("after"))
        assert len(requests) <= 2
        return reply([order_row(ordId=str(number)) for number in range(100)])

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), base_url="https://openapi.okx.com") as http:
            client = OkxRestClient(settings, http)
            with pytest.raises(TradingError) as error:
                await client.open_orders()
            assert error.value.status == 502
            assert requests == [None, "99"]

    asyncio.run(exercise())


@pytest.mark.parametrize("mode,perm,reason", [("long_short_mode", "read,trade", "单向持仓"), ("net_mode", "read", "交易权限")])
def test_connection_checks_empty_account_mode_and_permissions(settings, mode, perm, reason):
    def transport(request):
        assert request.method == "GET" and request.url.path == "/api/v5/account/config"
        return httpx.Response(200, json={"code": "0", "data": [dict(posMode=mode, perm=perm)]})

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), base_url="https://openapi.okx.com") as http:
            client = OkxRestClient(settings, http)
            with pytest.raises(TradingError, match=reason):
                await client.check_account_mode()
    asyncio.run(check())
