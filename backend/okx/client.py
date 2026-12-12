import asyncio
import base64
import hmac
import json
from time import monotonic
from uuid import uuid4
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

import httpx

from backend.config import Settings

from .models import (
    ZERO, TAKER_FEE, Position, Account, InstrumentRules, Order, OrderRequest, OrderState, TradingError,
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
        self._configure(
            settings.okx_api_key.get_secret_value(),
            settings.okx_api_secret.get_secret_value(),
            settings.okx_passphrase.get_secret_value(),
            simulated=settings.okx_simulated,
            http=http,
        )

    @classmethod
    def from_credentials(
        cls,
        api_key: str,
        api_secret: str,
        passphrase: str,
        *,
        simulated: bool,
        allow_live: bool = False,
        http: httpx.AsyncClient | None = None,
    ) -> "OkxRestClient":
        """Construct an OkxRestClient directly from explicit credentials."""
        if not simulated and not allow_live:
            raise RuntimeError("Live OKX execution requires explicit live confirmation")
        if not (api_key and api_secret and passphrase):
            raise RuntimeError("OKX execution requires API key, secret and passphrase")
        client = cls.__new__(cls)
        client._configure(api_key, api_secret, passphrase, simulated=simulated, http=http)
        return client

    def _configure(
        self,
        api_key: str,
        api_secret: str,
        passphrase: str,
        *,
        simulated: bool,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self.simulated = simulated
        self.api_key = api_key
        self.secret = api_secret.encode()
        self.passphrase = passphrase
        self.http = http if http is not None else httpx.AsyncClient(base_url="https://openapi.okx.com", timeout=5)
        self.instrument_rules: dict[str, InstrumentRules] = {}
        self.allowed: set[str] = set()
        self.rules_at = 0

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
            raise TradingError(f"OKX 拒绝请求 ({code})，请核对订单状态及模拟盘配置", 502)
        rows = result.get("data")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise _invalid_response()
        if any(row.get("sCode", "0") != "0" for row in rows):
            error = next(row["sCode"] for row in rows if row.get("sCode", "0") != "0")
            raise TradingError(f"OKX 拒绝请求 ({error})，请核对订单状态及模拟盘配置", 502)
        return rows

    async def rules(self, instrument: str) -> InstrumentRules:
        if not self.instrument_rules or monotonic() - self.rules_at >= 3600:
            rows = await self.request("GET", "/api/v5/public/instruments", params={"instType": "SWAP"}, private=False)
            fees = {}
            if any(r.get("groupId") for r in rows):
                try:
                    rates = await self.request("GET", "/api/v5/account/trade-fee", params={"instType": "SWAP"})
                    fees = {g["groupId"]: max(ZERO, -_decimal(g["taker"])) for r in rates
                            for g in r.get("feeGroup", []) if g.get("groupId") and g.get("taker")}
                except TradingError:
                    # Exit orders still need contract sizes when the fee service is unavailable.
                    pass
            self.instrument_rules = parse_rules(rows, fees)
            self.rules_at = monotonic()
        if instrument not in self.instrument_rules:
            raise TradingError("缺少可交易的 USDT 线性合约规格", 404)
        return self.instrument_rules[instrument]

    async def check_account_mode(self):
        rows = await self.request("GET", "/api/v5/account/config")
        if not rows or not rows[0].get("posMode"):
            raise _invalid_response()
        if rows[0]["posMode"] != "net_mode":
            raise TradingError("账户使用双向持仓，请在 OKX 切换为单向持仓模式")
        if "trade" not in rows[0].get("perm", "").split(","):
            raise TradingError("当前 API Key 缺少交易权限")

    async def positions(self) -> dict[str, Position]:
        rows = await self.request("GET", "/api/v5/account/positions", params={"instType": "SWAP"})
        result = {}
        for row in rows:
            qty = _decimal(row.get("pos"))
            if not qty:
                continue
            symbol = row.get("instId", "")
            if row.get("mgnMode") != "isolated" or row.get("posSide") != "net" or not symbol.endswith("-USDT-SWAP"):
                raise TradingError("账户存在非逐仓 USDT 单向合约，请在 OKX 核对仓位")
            rules = await self.rules(symbol)
            def field(key):
                return _decimal(row.get(key), allow_empty=True)
            result[symbol] = Position(
                symbol, "long" if qty > 0 else "short", abs(qty), rules.base(abs(qty)),
                _decimal(row.get("avgPx"), positive=True), _decimal(row.get("markPx"), positive=True),
                int(_decimal(row.get("lever"), positive=True)), field("margin"), field("upl"), field("pnl"),
                -field("fee"), -field("fundingFee"), field("liqPx") or None, position_id=row.get("posId", ""),
                taker_fee=rules.taker_fee,
            )
        return result

    async def stop_filled(self, symbol, algo_id):
        rows = await self.request("GET", "/api/v5/trade/orders-algo-history",
                                  params={"ordType": "conditional", "algoId": algo_id})
        return any(row.get("instId") == symbol and row.get("state") == "effective" for row in rows)

    async def settlement(self, symbol, position_id, opened):
        rows = await self.request("GET", "/api/v5/account/positions-history",
                                  params={"instType": "SWAP", "instId": symbol, "limit": "20"})
        row = next((r for r in rows if r.get("posId") == position_id and
                    int(r["uTime"]) >= int(opened - 5) * 1000 and r.get("type") != "1"), None)
        if row:
            return dict(net_pnl_usdt=str(_decimal(row["realizedPnl"])), fees_usdt=str(-_decimal(row["fee"])),
                        funding_usdt=str(-_decimal(row["fundingFee"], allow_empty=True)),
                        exit_price=row.get("closeAvgPx"), liquidated=row.get("type") in ("3", "4"))

    async def account(self):
        balances, positions = await asyncio.gather(
            self.request("GET", "/api/v5/account/balance", params={"ccy": "USDT"}), self.positions())
        details = balances[0].get("details") if balances else None
        if not isinstance(details, list):
            raise _invalid_response()
        row = next((r for r in details if isinstance(r, dict) and r.get("ccy") == "USDT"), {})
        return Account(_decimal(row.get("availBal", row.get("cashBal"))),
                       _decimal(row.get("eq", row.get("cashBal"))), positions)

    async def mark(self, instrument):
        rows = await self.request("GET", "/api/v5/public/mark-price",
                                  params={"instType": "SWAP", "instId": instrument}, private=False)
        return _decimal(rows[0].get("markPx") if rows else None, positive=True)

    async def set_leverage(self, instrument, leverage):
        if instrument not in self.allowed or leverage not in (1, 2, 3):
            raise TradingError("不在合格池或杠杆超限")
        await self.request("POST", "/api/v5/account/set-leverage",
                           data={"instId": instrument, "lever": str(leverage), "mgnMode": "isolated"})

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
        if not row.get("instId"):
            raise _invalid_response()
        return Order(
            _order_id(row), side, order_type, _decimal(row.get("sz"), positive=True),
            _decimal(row.get("px"), allow_empty=order_type not in ("limit", "post_only"), default=None, positive=True),
            row["instId"], state, _decimal(row.get("accFillSz")),
            _decimal(row.get("avgPx"), allow_empty=True, default=None, positive=True),
            client_order_id or None, row.get("reduceOnly") in (True, "true"), fee_usdt=-fee - rebate)

    async def _pending(self, path, key, **filters):
        params = {"instType": "SWAP", **filters, "limit": "100"}
        result, seen = [], set()
        while True:
            rows = await self.request("GET", "/api/v5/trade/" + path, params=params)
            result.extend(rows)
            if len(rows) < 100:
                return result
            cursor = rows[-1].get(key)
            if not cursor or cursor in seen:
                raise _invalid_response()
            seen.add(cursor)
            params["after"] = cursor

    async def open_orders(self):
        return [self.parse_order(r) for r in await self._pending("orders-pending", "ordId")]

    async def order(self, instrument, order_id=None, *, client_order_id=None):
        lookup = {"ordId": order_id} if order_id else {"clOrdId": client_order_id}
        rows = await self.request("GET", "/api/v5/trade/order", params={"instId": instrument, **lookup})
        if not rows:
            raise TradingError("订单不存在", 404)
        return self.parse_order(rows[0])

    async def place(self, request: OrderRequest, mark=None, *, client_order_id=None):
        symbol = request.instrument
        if not request.reduce_only and symbol not in self.allowed:
            raise TradingError("不在情报合格池")
        (await self.rules(symbol)).check(request)
        kind = "market" if request.price is None else "ioc" if request.ioc else "limit"
        cid = client_order_id or uuid4().hex
        data = {"instId": symbol, "tdMode": "isolated", "posSide": "net", "side": request.side,
                "ordType": kind, "sz": format(request.size, "f"), "clOrdId": cid,
                "reduceOnly": request.reduce_only}
        if request.price:
            data["px"] = format(request.price, "f")
        if not request.reduce_only:
            if not request.stop:
                raise TradingError("入场必须附带止损")
            data["attachAlgoOrds"] = [{"slTriggerPx": format(request.stop, "f"), "slOrdPx": "-1",
                                       "slTriggerPxType": "mark", "attachAlgoClOrdId": "s" + cid[:31]}]
        try:
            rows = await self.request("POST", "/api/v5/trade/order", data=data)
        except TradingError as failure:
            try:
                return await self.order(symbol, client_order_id=cid)
            except TradingError:
                raise failure from None
        if len(rows) != 1:
            raise _invalid_response()
        return Order(_order_id(rows[0]), request.side, kind, request.size, request.price, symbol,
                     client_order_id=cid, reduce_only=request.reduce_only, leverage=request.leverage)

    async def algos(self, *, all_types=False):
        kinds = ("conditional", "oco", "trigger", "move_order_stop", "chase", "iceberg", "twap", "smart_iceberg") if all_types else ("conditional",)
        results = await asyncio.gather(*(self._pending("orders-algo-pending", "algoId", ordType=k) for k in kinds))
        return [item for page in results for item in page]

    async def stop(self, pos, price, cid):
        rows = await self.request("POST", "/api/v5/trade/order-algo", data={
            "instId": pos.instrument, "tdMode": "isolated", "posSide": "net", "side": pos.close_side,
            "reduceOnly": True, "ordType": "conditional", "sz": format(pos.contracts, "f"),
            "slTriggerPx": format(price, "f"), "slTriggerPxType": "mark", "slOrdPx": "-1", "algoClOrdId": cid})
        if not rows or not rows[0].get("algoId"):
            raise _invalid_response()
        return rows[0]["algoId"]

    async def cancel_algos(self, rows):
        for index in range(0, len(rows), 10):
            await self.request("POST", "/api/v5/trade/cancel-algos", data=[
                {"instId": r["instId"], "algoId": r["algoId"]} for r in rows[index:index + 10]])

    async def close_position(self, instrument):
        await self.request("POST", "/api/v5/trade/close-position",
                           data={"instId": instrument, "mgnMode": "isolated", "posSide": "net",
                                 "autoCxl": True, "clOrdId": uuid4().hex})

    async def close_all(self):
        for symbol in await self.positions():
            await self.close_position(symbol)

    async def reduce(self, pos, size, cid):
        rows = await self.request("GET", "/api/v5/market/ticker", params={"instId": pos.instrument}, private=False)
        if not rows:
            raise _invalid_response()
        bid, ask = (_decimal(rows[0].get(k), positive=True) for k in ("bidPx", "askPx"))
        mid = (bid + ask) / 2
        price = None
        if (ask - bid) / mid > Decimal("0.003"):
            rule = await self.rules(pos.instrument)
            price = rule.round_price(mid * (1 - pos.sign * Decimal("0.002")), up=pos.sign > 0)
        return await self.place(OrderRequest(instrument=pos.instrument, side=pos.close_side, size=size,
                                             price=price, ioc=bool(price), reduce_only=True), client_order_id=cid)

    async def wait_for_cancellations(self, ids: set[str]) -> None:
        for attempt in range(5):
            if not ids.intersection(order.id for order in await self.open_orders()):
                return
            if attempt < 4:
                await asyncio.sleep(0.2)
        raise TradingError("OKX 尚未确认全部撤单", 502)

    async def cancel(self, instrument, order_id: str) -> None:
        try:
            await self.request("POST", "/api/v5/trade/cancel-order", data={"instId": instrument, "ordId": order_id})
        except TradingError as error:
            try:
                order = await self.order(instrument, order_id)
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
                    {"instId": order.instrument, "ordId": order.id} for order in orders[start:start + 20]
                ])
            except TradingError:
                # The pending book can confirm completion even after a failed batch response.
                pass
        if orders:
            await self.wait_for_cancellations({order.id for order in orders})
        return len(orders)

    async def close(self) -> None:
        await self.http.aclose()



def parse_rules(rows, fees=None):
    specs = {}
    for row in rows:
        symbol = row.get("instId")
        if not symbol:
            raise _invalid_response()
        if (not symbol.endswith("-USDT-SWAP") or row.get("state", "live") != "live"
                or row.get("ctType", "linear") != "linear" or row.get("ctValCcy") != symbol.split("-")[0]):
            continue
        specs[symbol] = InstrumentRules(*(_decimal(row.get(k), positive=True)
                                          for k in ("tickSz", "lotSz", "minSz", "ctVal")), row["ctValCcy"],
                                          (fees or {}).get(row.get("groupId"), TAKER_FEE))
    return specs
