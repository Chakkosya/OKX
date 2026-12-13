from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from intel.backtest_engine import BacktestDataError, BacktestParams
from intel.config import MacroEvent, Preset
from intel.service import IntelService, IntelServiceError

router = APIRouter(prefix="/api/v1")


async def service_for(request: Request) -> IntelService:
    return request.app.state.intel_service


def intel_error_response(request: Request, error: IntelServiceError) -> JSONResponse:
    headers = {"Retry-After": str(error.retry_after)} if error.retry_after is not None else None
    return JSONResponse({"detail": str(error)}, status_code=error.status, headers=headers)


@router.get("/ai-context")
async def ai_context(service: IntelService = Depends(service_for)):
    return service.ai_context()


@router.get("/intel/health")
async def health(service: IntelService = Depends(service_for)):
    context = service.ai_context()
    return {"status": "ok", "schema_version": context["schema_version"],
            "data_freshness_ok": context["data_freshness_ok"]}


@router.get("/intel/dashboard")
async def dashboard(service: IntelService = Depends(service_for)):
    return service.dashboard()


@router.post("/intel/refresh")
async def refresh(service: IntelService = Depends(service_for)):
    return await service.refresh()


@router.get("/intel/tracker")
async def tracker(service: IntelService = Depends(service_for)):
    return service.tracker()


@router.get("/intel/backtest/latest")
async def latest_backtest(service: IntelService = Depends(service_for)):
    return service.latest_backtest()


@router.post("/intel/backtest")
async def backtest(params: BacktestParams | None = None, service: IntelService = Depends(service_for)):
    try:
        return await service.backtest(params if params is not None else BacktestParams())
    except BacktestDataError as error:
        raise HTTPException(422, str(error)) from None


async def refresh_local_gate(request: Request):
    trading = getattr(request.app.state, "trading", None)
    if trading and not trading.settings.ai_context_url:
        trading.raw = await trading.context()
        trading.changed()


@router.post("/intel/news/{alert_id:path}/dismiss")
@router.delete("/intel/news/{alert_id:path}/dismiss")
async def dismiss_news(alert_id: str, request: Request, service: IntelService = Depends(service_for)):
    gate = await service.dismiss_news(alert_id, request.method == "POST")
    await refresh_local_gate(request)
    return gate


@router.get("/intel/config")
async def config(service: IntelService = Depends(service_for)):
    return service.store.config().public_view()


@router.patch("/intel/config")
async def patch_config(updates: dict, request: Request, service: IntelService = Depends(service_for)):
    try:
        result = await service.update_config(updates)
    except ValidationError as error:
        fields = ", ".join(".".join(map(str, item["loc"])) for item in error.errors())
        raise HTTPException(422, f"配置字段无效：{fields}") from None
    if updates.keys() & {"news_blackout_enabled", "news_blackout_hours", "news_emergency_exit"}:
        await refresh_local_gate(request)
    return result


@router.post("/intel/config/preset/{preset}")
async def preset(preset: Preset, service: IntelService = Depends(service_for)):
    return await service.set_preset(preset)


@router.post("/intel/macro-events", status_code=201)
async def add_macro_event(event: MacroEvent, service: IntelService = Depends(service_for)):
    return await service.add_macro_event(event)


@router.delete("/intel/macro-events/{event_id}")
async def remove_macro_event(event_id: str, service: IntelService = Depends(service_for)):
    await service.remove_macro_event(event_id)
    return {"ok": True}


@router.post("/intel/notify/test")
async def notify_test(service: IntelService = Depends(service_for)):
    return await service.notify_test()


def create_intel_app(service: IntelService | None = None, dist_dir: Path | None = None) -> FastAPI:
    application = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    application.state.intel_service = service if service is not None else IntelService()
    application.add_exception_handler(IntelServiceError, intel_error_response)
    application.include_router(router)
    dist = dist_dir if dist_dir is not None else Path(__file__).resolve().parents[1] / "frontend" / "dist"

    @application.middleware("http")
    async def no_cache(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @application.get("/")
    @application.get("/intel.html")
    async def index():
        if (dist / "intel.html").is_file():
            return FileResponse(dist / "intel.html")
        return {"name": "OKX 市场情报与风控", "ai_context": "/api/v1/ai-context"}

    if (dist / "assets").is_dir():
        application.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")
    return application
