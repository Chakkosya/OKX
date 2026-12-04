import asyncio
import base64
import hmac
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

import httpx

from backend.config import Settings

from .models import (
    INSTRUMENT, ZERO, Account, InstrumentRules, Order, OrderRequest, OrderState, TradingError,
)


def _invalid_response() -> TradingError:
    return TradingError("OKX 响应格式异常，请核对订单状态", 502)


def _decimal(value, *, allow_empty=False, default=ZERO, positive=False):
    if allow_empty and (value is None or value == ""):
        return default
    if type(value) not in (str, int, float, Decimal):
        raise _invalid_response()
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise _invalid_response() from None
    if not number.is_finite() or (positive and number <= ZERO):
        raise _invalid_response()
    return number


def _order_id(row: dict) -> str:
    value = row.get("ordId")
    if not isinstance(value, str) or not value:
        raise _invalid_response()
    return value


class OkxRestClient:
    def __init__(self, settings: Settings, http: httpx.AsyncClient | None = None):
        if not settings.okx_simulated and not settings.okx_allow_live:
            raise RuntimeError("Live OKX execution requires OKX_ALLOW_LIVE=true")
        if not settings.okx_credentials_configured:
            raise RuntimeError("OKX execution requires API key, secret and passphrase")
        self.simulated = settings.okx_simulated
        self.api_key = settings.okx_api_key.get_secret_value()
        self.secret = settings.okx_api_secret.get_secret_value().encode()
        self.passphrase = settings.okx_passphrase.get_secret_value()
        self.http = http if http is not None else httpx.AsyncClient(base_url="https://openapi.okx.com", timeout=5)
        self.instrument_rules: InstrumentRules | None = None

    async def request(self, method: str, path: str, *, params=None, data=None, private=True) -> list[dict]:
        target = f"{path}?{urlencode(params)}" if params else path
        body = json.dumps(data, separators=(",", ":")) if data is not None else ""
        headers = {"Content-Type": "application/json"}
        if self.simulated:
            headers["x-simulated-trading"] = "1"
        if private:
            timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            prehash = f"{timestamp}{method}{target}{body}".encode()
            signature = base64.b64encode(hmac.digest(self.secret, prehash, "sha256")).decode()
            headers.update({
                "OK-ACCESS-KEY": self.api_key,
                "OK-ACCESS-SIGN": signature,
                "OK-ACCESS-TIMESTAMP": timestamp,
                "OK-ACCESS-PASSPHRASE": self.passphrase,
            })
        try:
            response = await self.http.request(method, target, headers=headers, content=body)
            response.raise_for_status()
            result = response.json()
        except (httpx.HTTPError, ValueError):
            raise TradingError("OKX 请求失败，请核对订单状态", 502) from None
        if not isinstance(result, dict) or not isinstance(result.get("code"), str):
            raise _invalid_response()
        code = result["code"]
        if method == "GET" and path == "/api/v5/trade/order" and code == "51603":
            raise TradingError("订单不存在", 404)
        if code != "0":
            raise TradingError("OKX 拒绝请求，请核对订单状态及模拟盘配置", 502)
        rows = result.get("data")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise _invalid_response()
        if any(row.get("sCode", "0") != "0" for row in rows):
            raise TradingError("OKX 拒绝请求，请核对订单状态及模拟盘配置", 502)
        return rows

    async def account(self) -> Account:
        balances, ticker = await asyncio.gather(
            self.request("GET", "/api/v5/account/balance", params={"ccy": "BTC,USDT"}),
            self.request("GET", "/api/v5/market/ticker", params={"instId": INSTRUMENT}, private=False),
        )
        details = balances[0].get("details") if balances else None
        if not isinstance(details, list) or not details or not ticker:
            raise _invalid_response()
        cash = {}
        for row in details:
            if not isinstance(row, dict) or not isinstance(row.get("ccy"), str) or "cashBal" not in row:
                raise _invalid_response()
            cash[row["ccy"]] = _decimal(row["cashBal"], allow_empty=True)
        return Account(cash.get("USDT", ZERO), cash.get("BTC", ZERO), _decimal(ticker[0].get("last"), positive=True))

    async def rules(self) -> InstrumentRules:
        if self.instrument_rules is None:
            rows = await self.request(
                "GET", "/api/v5/public/instruments", params={"instType": "SPOT", "instId": INSTRUMENT},
                private=False,
            )
            if not rows:
                raise _invalid_response()
            row = rows[0]
            self.instrument_rules = InstrumentRules(
                _decimal(row.get("tickSz"), positive=True),
                _decimal(row.get("lotSz"), positive=True),
                _decimal(row.get("minSz"), positive=True),
            )
        return self.instrument_rules

    @staticmethod
    def parse_order(row: dict) -> Order:
        try:
            state: OrderState = {
                "live": "open", "partially_filled": "open", "filled": "filled",
                "canceled": "canceled", "mmp_canceled": "canceled",
            }[row["state"]]
        except (KeyError, TypeError):
            raise _invalid_response() from None
        side, order_type = row.get("side"), row.get("ordType")
        client_order_id = row.get("clOrdId")
        if side not in ("buy", "sell") or not isinstance(order_type, str) or not order_type:
            raise _invalid_response()
        if client_order_id is not None and not isinstance(client_order_id, str):
            raise _invalid_response()
        fee = _decimal(row.get("fee"), allow_empty=True)
        rebate = _decimal(row.get("rebate"), allow_empty=True)
        fee_btc = fee if row.get("feeCcy") == "BTC" else ZERO
        rebate_btc = rebate if row.get("rebateCcy") == "BTC" else ZERO
        return Order(
            _order_id(row), side, order_type, _decimal(row.get("sz"), positive=True),
            _decimal(row.get("px"), allow_empty=order_type not in ("limit", "post_only"), default=None, positive=True),
            state, _decimal(row.get("accFillSz")),
            _decimal(row.get("avgPx"), allow_empty=True, default=None, positive=True),
            base_fee=max(fee_btc, rebate_btc) if fee_btc > ZERO and rebate_btc > ZERO else fee_btc + rebate_btc,
            client_order_id=client_order_id or None,
        )

    async def open_orders(self) -> list[Order]:
        params = {"instType": "SPOT", "instId": INSTRUMENT, "limit": "100"}
        orders = []
        cursors = set()
        while True:
            rows = await self.request("GET", "/api/v5/trade/orders-pending", params=params)
            orders.extend(self.parse_order(row) for row in rows)
            if len(rows) < 100:
                return orders
            cursor = orders[-1].id
            if cursor in cursors:
                raise _invalid_response()
            cursors.add(cursor)
            params["after"] = cursor

    async def order(self, order_id: str | None = None, *, client_order_id: str | None = None) -> Order:
        if bool(order_id) == bool(client_order_id):
            raise ValueError("Specify exactly one order ID")
        lookup = {"ordId": order_id} if order_id else {"clOrdId": client_order_id}
        rows = await self.request("GET", "/api/v5/trade/order", params={"instId": INSTRUMENT, **lookup})
        if not rows:
            raise TradingError("订单不存在", 404)
        if len(rows) != 1:
            raise _invalid_response()
        return self.parse_order(rows[0])

    async def place(
        self, request: OrderRequest, mark: Decimal, *, maker_only: bool = False, client_order_id: str | None = None,
    ) -> Order:
        order_type = "market" if request.price is None else "post_only" if maker_only else "limit"
        data = {
            "instId": INSTRUMENT, "tdMode": "cash", "side": request.side,
            "ordType": order_type, "sz": format(request.size, "f"),
        }
        if request.price is None:
            data.update(tgtCcy="base_ccy", banAmend=True)
        else:
            data["px"] = format(request.price, "f")
        if client_order_id is not None:
            data["clOrdId"] = client_order_id
        rows = await self.request("POST", "/api/v5/trade/order", data=data)
        if len(rows) != 1:
            raise _invalid_response()
        return Order(_order_id(rows[0]), request.side, order_type, request.size, request.price,
                     client_order_id=client_order_id)

    async def wait_for_cancellations(self, ids: set[str]) -> None:
        for attempt in range(5):
            if not ids.intersection(order.id for order in await self.open_orders()):
                return
            if attempt < 4:
                await asyncio.sleep(0.2)
        raise TradingError("OKX 尚未确认全部撤单", 502)

    async def cancel(self, order_id: str) -> None:
        try:
            await self.request("POST", "/api/v5/trade/cancel-order", data={"instId": INSTRUMENT, "ordId": order_id})
        except TradingError as error:
            try:
                order = await self.order(order_id)
            except TradingError as lookup_error:
                if lookup_error.status == 404:
                    raise lookup_error from None
                raise error from None
            if order.state != "open":
                return
            raise
        await self.wait_for_cancellations({order_id})

    async def cancel_all(self) -> int:
        orders = await self.open_orders()
        for start in range(0, len(orders), 20):
            try:
                await self.request("POST", "/api/v5/trade/cancel-batch-orders", data=[
                    {"instId": INSTRUMENT, "ordId": order.id} for order in orders[start:start + 20]
                ])
            except TradingError:
                # The pending book can confirm completion even after a failed batch response.
                pass
        if orders:
            await self.wait_for_cancellations({order.id for order in orders})
        return len(orders)

    async def close(self) -> None:
        await self.http.aclose()
