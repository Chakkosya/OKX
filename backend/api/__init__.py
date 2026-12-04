import asyncio

from fastapi import APIRouter, Depends, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, SecretStr

from backend.auth import COOKIE, origin_allowed, require_auth
from backend.okx.models import Money, Order, OrderRequest
from backend.risk import RiskPatch
from backend.strategy import GridPatch, StrategyId
from backend.strategy.backtest import BacktestRequest, Comparison, compare
from backend.trading import TradingService

public = APIRouter(prefix="/api")
protected = APIRouter(prefix="/api", dependencies=[Depends(require_auth)])
stream = APIRouter()


class LoginRequest(BaseModel):
    token: SecretStr


class MarkRequest(BaseModel):
    price: Money


def trading(request: Request) -> TradingService:
    return request.app.state.trading


@public.get("/health")
async def health():
    return {"status": "ok"}


@public.post("/auth/login")
async def login(body: LoginRequest, request: Request, response: Response):
    auth = request.app.state.auth
    cookie = auth.login(request.client.host if request.client else "local", body.token.get_secret_value())
    response.set_cookie(
        COOKIE, cookie, max_age=auth.settings.app_session_ttl_seconds, secure=auth.settings.app_cookie_secure,
        httponly=True, samesite="strict", path="/",
    )
    return {"authenticated": True}


@protected.post("/auth/logout")
async def logout(request: Request, response: Response):
    auth = request.app.state.auth
    auth.revoke(request)
    response.delete_cookie(COOKIE, httponly=True, samesite="strict", secure=auth.settings.app_cookie_secure, path="/")
    return {"authenticated": False}


@protected.get("/auth/me")
async def me():
    return {"authenticated": True}


@protected.get("/account")
async def account(service: TradingService = Depends(trading)):
    async with service.lock:
        return await service.account_view()


@protected.post("/account/paper-mark")
async def paper_mark(body: MarkRequest, service: TradingService = Depends(trading)):
    async with service.lock:
        return await service.update_paper_mark(body.price)


@protected.get("/orders")
async def orders(service: TradingService = Depends(trading)) -> list[Order]:
    async with service.lock:
        return await service.exchange.open_orders()


@protected.post("/orders", status_code=201)
async def place(body: OrderRequest, service: TradingService = Depends(trading)) -> Order:
    async with service.lock:
        return await service.place(body)


@protected.delete("/orders/{order_id}", status_code=204)
async def cancel(order_id: str, service: TradingService = Depends(trading)):
    async with service.lock:
        await service.cancel(order_id)


@protected.get("/strategies")
async def strategies(service: TradingService = Depends(trading)):
    async with service.lock:
        return [strategy.view() for strategy in service.strategies.values()]


@protected.patch("/strategies/{strategy_id}")
async def patch_strategy(strategy_id: StrategyId, body: GridPatch, service: TradingService = Depends(trading)):
    async with service.lock:
        return service.patch_strategy(strategy_id, body)


@protected.post("/strategies/{strategy_id}/start")
async def start(strategy_id: StrategyId, service: TradingService = Depends(trading)):
    async with service.lock:
        return await service.start(strategy_id)


@protected.post("/strategies/{strategy_id}/stop")
async def stop(strategy_id: StrategyId, service: TradingService = Depends(trading)):
    async with service.lock:
        return await service.stop(strategy_id)


@protected.get("/risk")
async def risk(service: TradingService = Depends(trading)):
    ai_gate = await service.ai_risk_gate()
    async with service.lock:
        return {**service.risk.view(), "cancel_pending": service.cancel_pending, "ai_risk_gate": ai_gate}


@protected.patch("/risk")
async def patch_risk(body: RiskPatch, service: TradingService = Depends(trading)):
    async with service.lock:
        return await service.patch_risk(body)


@protected.post("/risk/emergency-stop")
async def emergency_stop(service: TradingService = Depends(trading)):
    service.risk.kill_switch = True
    async with service.lock:
        return {"cancelled": await service.halt_and_cancel(manual=True), "kill_switch": True}


@protected.post("/backtest/compare")
def backtest(body: BacktestRequest) -> Comparison:
    return compare(body)


@stream.websocket("/ws/stream")
async def websocket(connection: WebSocket):
    auth = connection.app.state.auth
    trading_service = connection.app.state.trading
    if not origin_allowed(connection, auth) or not auth.authorized(connection):
        await connection.close(code=1008)
        return
    await connection.accept()
    previous = -1
    try:
        while auth.authorized(connection):
            revision = trading_service.revision
            if revision != previous:
                await connection.send_json({"type": "update", "revision": revision})
                previous = revision
            try:
                message = await asyncio.wait_for(connection.receive(), timeout=1)
                if message["type"] == "websocket.disconnect":
                    return
            except TimeoutError:
                pass
        await connection.close(code=1008)
    except WebSocketDisconnect:
        pass
