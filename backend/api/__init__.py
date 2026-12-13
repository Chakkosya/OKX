import asyncio
import csv
import io
import json
from time import time
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, SecretStr

from backend.auth import COOKIE, origin_allowed, require_auth
from backend.integrations.agy_login import AgyLoginManager
from backend.integrations.ai_engine import AiEngine, validate_openai_base_url
from backend.integrations.ai_trader import AiTraderService
from backend.integrations.store import trading_profile, AiConfig, IntegrationStore, ReasoningEffort, is_blank_or_masked
from backend.integrations.ai_engine import resolve_agy_binary
from backend.okx.models import Money, Order, TradingError
from backend.risk import RiskPatch
from backend.strategy.backtest import BacktestRequest, Comparison, compare
from backend.trading import TradingService

public = APIRouter(prefix="/api")
protected = APIRouter(prefix="/api", dependencies=[Depends(require_auth)])
stream = APIRouter()


class LoginRequest(BaseModel):
    token: SecretStr


class MarkRequest(BaseModel):
    instrument: str = Field(pattern=r"^[A-Z0-9]+-USDT-SWAP$")
    price: Money


class OkxSlotPatch(BaseModel):
    api_key: SecretStr | None = None
    api_secret: SecretStr | None = None
    passphrase: SecretStr | None = None


class OkxIntegrationsPatch(BaseModel):
    demo: OkxSlotPatch | None = None
    live: OkxSlotPatch | None = None
    clear_demo: bool = False
    clear_live: bool = False


class OkxTestRequest(OkxSlotPatch):
    target: Literal["demo", "live"]


class OkxModeRequest(BaseModel):
    mode: Literal["paper", "shadow", "okx_demo", "okx_live"]
    confirm_phrase: str = ""
    acknowledge_live_risk: bool = False


class VoterPatch(BaseModel):
    provider: Literal["agy_cli", "gemini_api", "openai_compatible"]
    model: str
    reasoning_effort: ReasoningEffort = "auto"
    base_url: str = ""
    api_key: SecretStr | None = None
    agy_binary_path: str = "agy"
    timeout_seconds: int = Field(30, ge=5, le=600)
    saved_index: int | None = Field(None, ge=0)


class AiIntegrationsPatch(BaseModel):
    provider: Literal["agy_cli", "gemini_api", "openai_compatible"] | None = None
    model: str | None = None
    reasoning_effort: ReasoningEffort | None = None
    base_url: str | None = None
    api_key: SecretStr | None = None
    clear_api_key: bool = False
    agy_binary_path: str | None = None
    timeout_seconds: int | None = Field(default=None, ge=5, le=600)
    decision_timeout_seconds: int | None = Field(None, ge=0, le=7200)
    tool_timeout_seconds: int | None = Field(None, ge=5, le=300)
    execution_mode: Literal["advisory", "auto"] | None = None
    allow_live_auto: bool | None = None
    ai_risk_gate_enabled: bool | None = None
    auto_wake: bool | None = None
    voting: bool | None = None
    backup: VoterPatch | None = None
    clear_backup: bool = False
    review_mode: Literal["balanced", "strict"] | None = None
    modal_budget_usd: float | None = Field(None, gt=0, allow_inf_nan=False)
    voters: list[VoterPatch] | None = Field(None, max_length=4)
    confidence_threshold: float | None = Field(None, ge=0, le=1)
    strategy_prompt: str | None = Field(None, max_length=6000)
    modal_enabled: bool | None = None
    modal_app: str | None = Field(None, pattern="^[a-zA-Z0-9_-]{1,64}$")


class AgySubmitRequest(BaseModel):
    code: str


class AiAnalyzeRequest(BaseModel):
    background: bool = False
    instruction: str = ""
    auto_execute: bool = False


def trading(request: Request) -> TradingService:
    return request.app.state.trading


def integration_store(request: Request) -> IntegrationStore:
    return request.app.state.integrations


def agy_login_manager(request: Request) -> AgyLoginManager:
    return request.app.state.agy_login


def ai_engine_dep(request: Request) -> AiEngine:
    return request.app.state.ai_engine


def ai_trader_dep(request: Request) -> AiTraderService:
    return request.app.state.ai_trader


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
        return await service.update_paper_mark(body.instrument, body.price)


@protected.get("/orders")
async def orders(service: TradingService = Depends(trading)) -> list[Order]:
    async with service.lock:
        return await service.exchange.open_orders()


@protected.get("/risk")
async def risk(service: TradingService = Depends(trading)):
    ai_gate = await service.ai_risk_gate()
    async with service.lock:
        return {**service.risk.view(), "cancel_pending": service.cancel_pending, "ai_risk_gate": ai_gate}


@protected.patch("/risk")
async def patch_risk(body: RiskPatch, service: TradingService = Depends(trading)):
    async with service.lock:
        return await service.patch_risk(body)


class ProfilePatch(BaseModel):
    profile: Literal["steady", "balanced", "active"] | None = None
    limits: RiskPatch | None = None
    majors_only: bool | None = None
    min_confidence_threshold: float | None = Field(None, ge=0, le=1)
    ai_fallback_top_k: int | None = Field(None, ge=0, le=5)
    news_blackout_enabled: bool | None = None
    news_blackout_hours: float | None = Field(None, ge=1, le=24)
    news_emergency_exit: bool | None = None


@protected.patch("/trading-profile")
async def apply_profile(body: ProfilePatch, service: TradingService = Depends(trading)):
    preset = trading_profile(body.profile) if body.profile else {}
    updates = body.model_dump(exclude_none=True, exclude={"limits", "profile"})
    selection = {**preset.get("intel", {}), **updates}
    limits = body.limits.model_dump(exclude_unset=True, exclude={"kill_switch"}) if body.limits else {}
    patch = RiskPatch(**{**preset.get("limits", {}), **limits})
    async with service.lock:
        intel = service.runtime.intel
        if selection and not service.settings.ai_context_url:
            await intel.update_config(selection)
            service.raw = await service.context()
            service.runtime.scan_requested.set()
        if body.profile:
            service.store.update_ai(trading_profile=body.profile, strategy_prompt=preset["strategy_prompt"])
        risk = await service.patch_risk(patch)
    return dict(risk=risk, intel=intel.store.config().public_view(),
                integrations=_integrations_snapshot(service.store, service))


@protected.post("/risk/emergency-stop")
async def emergency_stop(service: TradingService = Depends(trading)):
    service.risk.kill_switch = True
    async with service.lock:
        return {"cancelled": await service.halt_and_cancel(manual=True), "kill_switch": True}


@protected.post("/backtest/compare")
def backtest(body: BacktestRequest) -> Comparison:
    return compare(body)


def _integrations_snapshot(store: IntegrationStore, service: TradingService) -> dict:
    agy_installed = resolve_agy_binary(store.state.ai.agy_binary_path) is not None
    view = store.public_view(active_mode=service.mode, agy_installed=agy_installed)
    view["profiles"] = {key: trading_profile(key) for key in ("steady", "balanced", "active")}
    view["default_strategy_prompt"] = view["profiles"][store.state.trading_profile]["strategy_prompt"]
    view["external_intel"] = bool(service.settings.ai_context_url)
    if service.runtime:
        view["confidence_threshold"] = service.runtime.intel.store.config().min_confidence_threshold
    return view


def _slot_dict(slot: OkxSlotPatch | None) -> dict[str, str | None] | None:
    if slot is None:
        return None
    return {
        "api_key": slot.api_key.get_secret_value() if slot.api_key is not None else None,
        "api_secret": slot.api_secret.get_secret_value() if slot.api_secret is not None else None,
        "passphrase": slot.passphrase.get_secret_value() if slot.passphrase is not None else None,
    }


@protected.get("/integrations")
async def get_integrations(
    store: IntegrationStore = Depends(integration_store),
    service: TradingService = Depends(trading),
):
    return _integrations_snapshot(store, service)


@protected.patch("/integrations/okx")
async def patch_okx_integrations(
    body: OkxIntegrationsPatch,
    store: IntegrationStore = Depends(integration_store),
    service: TradingService = Depends(trading),
):
    if (service.mode == "okx_demo" and (body.demo or body.clear_demo)
            or service.mode == "okx_live" and (body.live or body.clear_live)):
        raise TradingError("请切换到其他通道再修改正在使用的凭证")
    store.update_okx(
        demo=_slot_dict(body.demo),
        live=_slot_dict(body.live),
        clear_demo=body.clear_demo,
        clear_live=body.clear_live,
    )
    service.changed()
    return _integrations_snapshot(store, service)


@protected.post("/integrations/okx/test")
async def test_okx_integration(
    body: OkxTestRequest,
    service: TradingService = Depends(trading),
):
    return await service.test_okx_connection(body.target, _slot_dict(body))


@protected.post("/integrations/okx/mode")
async def switch_okx_mode(
    body: OkxModeRequest,
    service: TradingService = Depends(trading),
):
    async with service.lock:
        return await service.switch_mode(
            body.mode,
            confirm_phrase=body.confirm_phrase,
            acknowledge_live_risk=body.acknowledge_live_risk,
        )


@protected.patch("/integrations/ai")
async def patch_ai_integrations(
    body: AiIntegrationsPatch,
    trader: AiTraderService = Depends(ai_trader_dep),
    store: IntegrationStore = Depends(integration_store),
    service: TradingService = Depends(trading),
):
    target_provider = body.provider or store.state.ai.provider
    validated_base_url = body.base_url
    if body.base_url is not None and body.base_url.strip():
        if target_provider == "openai_compatible":
            validated_base_url = validate_openai_base_url(body.base_url)
    voters = None
    if body.voters is not None:
        voters = [engine_config(v, store) for v in body.voters]
    backup = engine_config(body.backup, store, backup=True) if body.backup else None
    if body.confidence_threshold is not None and not service.settings.ai_context_url:
        intel = service.runtime.intel
        if body.confidence_threshold != intel.store.config().min_confidence_threshold:
            await intel.update_config({"min_confidence_threshold": body.confidence_threshold, "preset": "custom"})
            service.raw = await service.context()
    state = store.state
    previous_keys = {trader.model_key(c): c.api_key for c in (state.ai, state.backup, *state.voters) if c}
    store.update_ai(
        decision_timeout_seconds=body.decision_timeout_seconds, tool_timeout_seconds=body.tool_timeout_seconds,
        backup=backup,
        clear_backup=body.clear_backup, review_mode=body.review_mode, modal_budget_usd=body.modal_budget_usd,
        voters=voters, auto_wake=body.auto_wake, voting=body.voting, modal_enabled=body.modal_enabled,
        modal_app=body.modal_app, strategy_prompt=body.strategy_prompt,
        provider=body.provider,
        model=body.model, reasoning_effort=body.reasoning_effort,
        base_url=validated_base_url,
        api_key=body.api_key.get_secret_value() if body.api_key is not None else None,
        clear_api_key=body.clear_api_key,
        agy_binary_path=body.agy_binary_path,
        timeout_seconds=body.timeout_seconds,
        execution_mode=body.execution_mode,
        allow_live_auto=body.allow_live_auto,
        ai_risk_gate_enabled=body.ai_risk_gate_enabled,
    )
    service.generation += 1
    for config in (state.ai, state.backup, *state.voters):
        if config and previous_keys.get(trader.model_key(config)) != config.api_key:
            trader.health.pop(trader.model_key(config), None)
    if service.runtime:
        service.runtime.scan_requested.set()
    service.changed()
    return _integrations_snapshot(store, service)


def engine_config(body, store, *, primary=False, backup=False):
    old = store.state.ai if primary else AiConfig()
    if backup:
        old = store.state.backup or AiConfig()
    elif not primary and body.saved_index is not None and body.saved_index < len(store.state.voters):
        old = store.state.voters[body.saved_index]
    url = validate_openai_base_url(body.base_url) if body.base_url and body.provider == "openai_compatible" else ""
    key = body.api_key.get_secret_value().strip() if body.api_key else ""
    if is_blank_or_masked(key) and (old.provider, old.base_url) == (body.provider, url):
        key = old.api_key
    return AiConfig(provider=body.provider, base_url=url, model=body.model.strip(), api_key=key,
                    reasoning_effort=body.reasoning_effort,
                    timeout_seconds=body.timeout_seconds, agy_binary_path=body.agy_binary_path)


class EngineTest(VoterPatch):
    primary: bool = True
    backup: bool = False


@protected.post("/integrations/ai/test")
async def test_ai_integration(
    body: EngineTest | None = None,
    store: IntegrationStore = Depends(integration_store),
    engine: AiEngine = Depends(ai_engine_dep),
    trader: AiTraderService = Depends(ai_trader_dep),
):
    config = engine_config(body, store, primary=body.primary, backup=body.backup) if body else store.state.ai
    result = await engine.test_connection(config, data_dir=store.data_dir)
    state = store.state
    if config in [state.ai, state.backup, *state.voters] or body is None or (
            body.primary and trader.model_key(config) == trader.model_key(state.ai) and config.api_key == state.ai.api_key):
        row = trader.health.setdefault(trader.model_key(config), {})
        row.update(checked_at=time(), latency_ms=result["latency_ms"])
        if result["ok"]:
            row.update(last_success=time(), error="", failures=0)
        else:
            row.update(error=result["detail"], failures=row.get("failures", 0) + 1)
        trader.trading.changed()
    return result


@protected.get("/integrations/ai/agy-status")
async def agy_status(
    store: IntegrationStore = Depends(integration_store),
    manager: AgyLoginManager = Depends(agy_login_manager),
):
    return await manager.status(store.state.ai.agy_binary_path)


@protected.post("/integrations/ai/agy-login/start")
async def agy_login_start(
    store: IntegrationStore = Depends(integration_store),
    manager: AgyLoginManager = Depends(agy_login_manager),
):
    return await manager.start(store.state.ai.agy_binary_path)


@protected.get("/integrations/ai/agy-login/status")
async def agy_login_status(manager: AgyLoginManager = Depends(agy_login_manager)):
    return manager.session_view()


@protected.post("/integrations/ai/agy-login/submit")
async def agy_login_submit(
    body: AgySubmitRequest,
    manager: AgyLoginManager = Depends(agy_login_manager),
):
    return await manager.submit_code(body.code)


@protected.post("/integrations/ai/agy-login/cancel")
async def agy_login_cancel(manager: AgyLoginManager = Depends(agy_login_manager)):
    return await manager.cancel()


@protected.get("/integrations/modal/status")
async def modal_status(request: Request):
    return request.app.state.modal_login.view()


class ModalLoginRequest(BaseModel):
    app: str | None = Field(default=None, pattern="^[a-zA-Z0-9_-]{1,64}$")


@protected.post("/integrations/modal/login")
async def modal_login(request: Request, body: ModalLoginRequest | None = None):
    return await request.app.state.modal_login.start(body.app if body else None)


class ModalToken(ModalLoginRequest):
    token_id: SecretStr
    token_secret: SecretStr


@protected.post("/integrations/modal/token")
async def modal_token(body: ModalToken, request: Request):
    return await request.app.state.modal_login.set_token(body.token_id.get_secret_value().strip(),
                                                         body.token_secret.get_secret_value().strip(), body.app)


@protected.post("/integrations/modal/cancel")
async def cancel_modal(request: Request):
    return await request.app.state.modal_login.cancel()


@protected.post("/integrations/modal/disconnect")
async def disconnect_modal(request: Request):
    return await request.app.state.modal_login.disconnect()


class ModalCheck(BaseModel):
    app: str = Field(pattern="^[a-zA-Z0-9_-]{1,64}$")


@protected.post("/integrations/modal/deploy")
async def deploy_modal(body: ModalCheck, request: Request):
    return request.app.state.modal_login.start_probe(body.app, deploy=True)


@protected.post("/integrations/modal/test")
async def test_modal(body: ModalCheck, request: Request):
    manager = request.app.state.modal_login
    manager.start_probe(body.app)
    return await manager.task


class ProtectionRequest(BaseModel):
    instrument: str | None = None


@protected.get("/ai/monitor")
async def monitor(trader: AiTraderService = Depends(ai_trader_dep)):
    return trader.monitor()


@protected.post("/ai/market/refresh")
async def refresh_market(service: TradingService = Depends(trading)):
    if not service.settings.ai_context_url:
        try:
            async with asyncio.timeout(120):
                await service.runtime.intel.refresh()
        except TimeoutError:
            raise TradingError("行情刷新超时（上限 120 秒）", 504) from None
        except OSError:
            raise TradingError("行情刷新失败，请检查网络和数据目录权限", 502) from None
    service.raw = await service.context()
    service.changed()
    return {"timestamp": service.raw.get("timestamp"), "fresh": bool(service.raw.get("data_freshness_ok"))}


@protected.get("/control/status")
async def control_status(service: TradingService = Depends(trading)):
    return {"mode": service.mode, "control": service.engine.control, "warning": service.last_error,
            "risk": service.risk.view()}


@protected.post("/control/breakeven")
async def breakeven(body: ProtectionRequest | None = None, service: TradingService = Depends(trading)):
    async with service.lock:
        return await service.engine.breakeven(body.instrument if body else None)


@protected.post("/control/pause")
async def pause(service: TradingService = Depends(trading)):
    async with service.lock:
        service.engine.pause()
        return {"control": service.engine.control}


@protected.post("/control/exit/{instrument}")
async def exit_one(instrument: str, service: TradingService = Depends(trading)):
    async with service.lock:
        await service.engine.exit_one(instrument)
        return {"pending": instrument in service.engine.state["exits"]}


@protected.post("/control/stop-and-close")
async def stop_and_close(service: TradingService = Depends(trading)):
    async with service.lock:
        service.engine.begin_stop()
        if service.mode in ("paper", "shadow"):
            await service.engine.drain()
        return {"control": service.engine.control}


@protected.post("/control/resume")
async def resume(service: TradingService = Depends(trading)):
    async with service.lock:
        service.engine.resume()
        return {"control": service.engine.control}


@protected.get("/ai/plans")
async def plans(service: TradingService = Depends(trading)):
    return list(reversed(service.active)) + [p for p in reversed(service.engine.plans) if p not in service.active][:30]


@protected.post("/ai/plans/{plan_id}/cancel")
async def cancel_plan(plan_id: str, service: TradingService = Depends(trading)):
    async with service.lock:
        await service.engine.cancel(plan_id)
        return {"status": "CANCELLED"}


@protected.get("/journal")
async def journal(service: TradingService = Depends(trading)):
    async with service.lock:
        return service.engine.journal.view(service.account or await service.reconcile(), service.risk)


class RuleSwitch(BaseModel):
    enabled: bool


@protected.get("/ai/memory")
async def ai_memory(trader: AiTraderService = Depends(ai_trader_dep)):
    t = trader.trading
    return trader.memory.view(t.mode, t.engine.journal)


@protected.post("/ai/memory/consolidate", status_code=202)
async def consolidate_memory(trader: AiTraderService = Depends(ai_trader_dep)):
    mode = trader.trading.mode
    trader.memory.request_consolidation(mode)
    return {"status": "queued", "mode": mode}


@protected.patch("/ai/memory/rules/{rule_id}")
async def switch_rule(rule_id: str, body: RuleSwitch, trader: AiTraderService = Depends(ai_trader_dep)):
    try:
        await trader.memory.edit_rule(trader.trading.mode, rule_id, body.enabled)
    except KeyError:
        raise TradingError("未找到规则", 404) from None
    except ValueError as exc:
        raise TradingError(str(exc), 400) from None
    return {"enabled": body.enabled}


@protected.delete("/ai/memory/rules/{rule_id}", status_code=204)
async def delete_rule(rule_id: str, trader: AiTraderService = Depends(ai_trader_dep)):
    try:
        await trader.memory.edit_rule(trader.trading.mode, rule_id, None)
    except KeyError:
        raise TradingError("未找到规则", 404) from None


@protected.post("/ai/analyze")
async def ai_analyze(
    body: AiAnalyzeRequest, response: Response,
    trader: AiTraderService = Depends(ai_trader_dep),
):
    t = trader.trading
    if body.auto_execute:
        t.ensure_can_trade()
    if body.background:
        response.status_code = 202
    return await trader.analyze(body.instruction, auto_execute=body.auto_execute, manual=True, background=body.background)


@protected.post("/ai/proposals/{proposal_id}/execute")
async def ai_execute_proposal(
    proposal_id: str,
    trader: AiTraderService = Depends(ai_trader_dep),
):
    return await trader.execute_proposal(proposal_id)


@protected.get("/ai/logs/export")
def export_logs(format: Literal["json", "csv"] = "json", trader: AiTraderService = Depends(ai_trader_dep)):
    headers = {"Content-Disposition": f'attachment; filename="ai-decisions.{format}"'}
    rows = list(trader.export_rows())
    if format == "json":
        return Response(json.dumps(rows, ensure_ascii=False, default=str), media_type="application/json", headers=headers)
    buf = io.StringIO()
    fields = ["created_at_beijing", "completed_at_beijing", "snapshot_at_beijing", "closed_at_beijing",
              "created_at", "completed_at", "audit_id", "mode", "source", "instrument", "outcome", "summary", "analysis",
              "funnel", "tools", "votes", "diagnostics", "review_context", "stress", "budget_preview", "trade"]
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    for row in rows:
        row["instrument"] = row.get("instrument") or (row.get("plan") or {}).get("instrument")
        writer.writerow({k: json.dumps(row[k], ensure_ascii=False, default=str)
                         if isinstance(row.get(k), (dict, list)) else row.get(k) for k in fields})
    return Response(buf.getvalue().encode("utf-8-sig"), media_type="text/csv", headers=headers)


@protected.get("/ai/logs")
async def ai_logs(kind: Literal["all", "automatic", "manual", "review", "closed", "errors"] = "all",
                  q: str = "", offset: int = 0, trader: AiTraderService = Depends(ai_trader_dep)):
    return trader.logs(kind, q.strip(), max(0, offset))


@protected.get("/ai/history")
async def ai_history(trader: AiTraderService = Depends(ai_trader_dep)):
    return trader.history()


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
                kind = "update" if trading_service.details_revision > previous else "quote"
                await connection.send_json({"type": kind, "revision": revision})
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
