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
from backend.strategy import GridParams
from backend.trading import TradingService

from conftest import KEY, PASSPHRASE, SECRET


def test_okx_demo_signs_request_and_cancels_using_mock_transport(settings):
    active = []

    def transport(request: httpx.Request):
        assert request.headers["x-simulated-trading"] == "1"
        path = request.url.path
        body = request.content.decode()
        if path != "/api/v5/market/ticker":
            assert request.headers["OK-ACCESS-KEY"] == KEY
            assert request.headers["OK-ACCESS-PASSPHRASE"] == PASSPHRASE
            timestamp = request.headers["OK-ACCESS-TIMESTAMP"]
            prehash = f"{timestamp}{request.method}{request.url.raw_path.decode()}{body}".encode()
            assert request.headers["OK-ACCESS-SIGN"] == base64.b64encode(hmac.digest(SECRET.encode(), prehash, "sha256")).decode()
        if path == "/api/v5/account/balance":
            assert request.url.params["ccy"] == "BTC,USDT"
            data = [{"details": [{"ccy": "USDT", "cashBal": "5000"}, {"ccy": "BTC", "cashBal": "0.012"}]}]
        elif path == "/api/v5/market/ticker":
            assert "OK-ACCESS-SIGN" not in request.headers
            data = [{"last": "100000"}]
        elif path == "/api/v5/trade/order":
            assert json.loads(body) == {
                "instId": "BTC-USDT", "tdMode": "cash", "side": "buy", "ordType": "post_only", "sz": "0.01", "px": "99000",
            }
            active.append({"ordId": "123", "side": "buy", "ordType": "post_only", "sz": "0.01", "px": "99000",
                           "state": "partially_filled", "accFillSz": "0.005", "avgPx": "99000",
                           "fee": "-0.000001", "feeCcy": "BTC"})
            data = [{"ordId": "123", "sCode": "0"}]
        elif path == "/api/v5/trade/orders-pending":
            assert request.url.params["instId"] == "BTC-USDT"
            data = active
        elif path == "/api/v5/trade/cancel-batch-orders":
            assert json.loads(body) == [{"instId": "BTC-USDT", "ordId": "123"}]
            active.clear()
            data = [{"ordId": "123", "sCode": "0"}]
        else:
            pytest.fail(f"Unexpected OKX endpoint {path}")
        return httpx.Response(200, json={"code": "0", "data": data})

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(transport), base_url="https://openapi.okx.com",
        ) as http:
            okx = OkxRestClient(settings, http)
            account = await okx.account()
            assert account.equity == Decimal("6200")
            order = await okx.place(OrderRequest(side="buy", size="0.01", price="99000"), account.mark, maker_only=True)
            assert order.id == "123"
            pending, = await okx.open_orders()
            assert pending.filled_size == Decimal("0.005")
            assert pending.base_fee == Decimal("-0.000001")
            assert await okx.cancel_all() == 1
            assert not await okx.open_orders()

    asyncio.run(exercise())


def test_okx_operation_rejection_masks_exchange_response(settings):
    async def exercise():
        transport = httpx.MockTransport(lambda _: httpx.Response(
            200, json={"code": "1", "data": [{"sCode": "50113", "sMsg": SECRET}]},
        ))
        async with httpx.AsyncClient(transport=transport, base_url="https://openapi.okx.com") as http:
            okx = OkxRestClient(settings, http)
            with pytest.raises(TradingError) as error:
                await okx.place(OrderRequest(side="buy", size="0.01"), Decimal("100000"))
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
        "ordId": "123", "side": "buy", "ordType": "post_only", "sz": "0.01", "px": "99000",
        "state": "live", "accFillSz": "0", **fields,
    }


@pytest.mark.parametrize("accepted", [True, False])
def test_grid_receipt_timeout_resolves_by_client_order_id(settings, accepted):
    service = TradingService(settings)
    strategy = service.strategies["fixed"]
    strategy.params = GridParams(levels=1)
    client_order_id = None
    lookups = []
    canceled = []

    def transport(request):
        nonlocal client_order_id
        path = request.url.path
        if path.endswith("orders-pending"):
            return reply([])
        if path.endswith("balance"):
            return reply([{"details": [{"ccy": "USDT", "cashBal": "5000"}]}])
        if path.endswith("ticker"):
            return reply([{"last": "100000"}])
        if path.endswith("instruments"):
            return reply([{"tickSz": "0.1", "lotSz": "0.00000001", "minSz": "0.00001"}])
        if path.endswith("/order") and request.method == "POST":
            client_order_id = json.loads(request.content)["clOrdId"]
            assert UUID(hex=client_order_id).hex == client_order_id
            assert strategy.rungs[0].client_order_id == client_order_id
            assert strategy.view()["active_orders"] == 1
            raise httpx.ReadTimeout("order receipt timed out", request=request)
        if path.endswith("/order"):
            assert request.url.params["clOrdId"] == client_order_id
            assert "ordId" not in request.url.params
            lookups.append(client_order_id)
            return reply([order_row(clOrdId=client_order_id)]) if accepted else reply([], "51603")
        if path.endswith("cancel-order"):
            canceled.append(json.loads(request.content)["ordId"])
            return reply([{"ordId": "123", "sCode": "0"}])
        pytest.fail(f"Unexpected OKX endpoint {path}")

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), base_url="https://openapi.okx.com") as http:
            service.exchange = OkxRestClient(settings, http)
            with pytest.raises(TradingError, match="OKX 请求失败") as error:
                await service.start("fixed")
            assert error.value.status == 502
            assert lookups == [client_order_id]
            assert canceled == (["123"] if accepted else [])
            assert not strategy.running and not strategy.rungs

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
                await service.portfolio()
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
                    await client.place(OrderRequest(side="buy", size="0.01"), Decimal("100000"))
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
                await client.cancel("123")
            else:
                with pytest.raises(TradingError) as error:
                    await client.cancel("123")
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


@pytest.mark.parametrize("side, fee, fee_ccy, rebate, rebate_ccy, expected", [
    ("buy", "-0.000002", "BTC", "", "", "-0.000002"),
    ("sell", "-0.2", "USDT", "", "", "0"),
    ("sell", "-0.2", "USDT", "0.000003", "BTC", "0.000003"),
    ("sell", "0.000002", "BTC", "0.000003", "BTC", "0.000003"),
    ("buy", "-0.000002", "BTC", "0.000003", "BTC", "0.000001"),
])
def test_order_base_fee_includes_btc_rebate(side, fee, fee_ccy, rebate, rebate_ccy, expected):
    order = OkxRestClient.parse_order(order_row(
        side=side, fee=fee, feeCcy=fee_ccy, rebate=rebate, rebateCcy=rebate_ccy, clOrdId="local123",
    ))
    assert order.base_fee == Decimal(expected)
    assert order.client_order_id == "local123"
