import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.api import protected, public, stream
from backend.auth import Auth
from backend.config import Settings
from backend.integrations.agy_login import AgyLoginManager
from backend.integrations.modal_login import ModalLogin
from backend.integrations.ai_engine import AiEngine
from backend.integrations.ai_trader import AiTraderService
from backend.integrations.store import IntegrationStore, trading_profile
from backend.risk import RiskPatch
from backend.okx.models import TradingError
from backend.time_display import beijing_time
from backend.trading import TradingService
from backend.runtime import Runtime
from intel.config import IntelStore
from intel.api import intel_error_response, router as intel_router
from intel.service import IntelService, IntelServiceError


def create_app(settings: Settings | None = None, dist_dir: Path | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        application.state.auth = Auth(settings)
        store = IntegrationStore(settings)
        agy_login = AgyLoginManager(settings.resolved_data_dir())
        ai_engine = AiEngine()
        service = TradingService(
            settings,
            intel_context=application.state.intel_service.ai_context,
            store=store,
        )
        if not any((store.data_dir / name).exists() for name in ("limits.json", "config.json", "integrations.json", "trade_plans.json")):
            profile = trading_profile("balanced")
            service.risk.update_limits(RiskPatch(**profile["limits"]))
            await application.state.intel_service.update_config(profile["intel"])
        ai_trader = AiTraderService(service, store, ai_engine)
        application.state.integrations = store
        application.state.agy_login = agy_login
        application.state.modal_login = ModalLogin(store, ai_trader.meter)
        application.state.ai_engine = ai_engine
        application.state.trading = service
        application.state.ai_trader = ai_trader
        service.runtime = Runtime(service, application.state.intel_service, ai_trader)
        if service.mode == "paper":
            await service.cycle()
        task = asyncio.create_task(service.runtime.run())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            if ai_trader.task and not ai_trader.task.done():
                ai_trader.task.cancel()
                with suppress(asyncio.CancelledError):
                    await ai_trader.task
            await application.state.modal_login.cancel(shutdown=True)
            await agy_login.close()
            await service.exchange.close()

    application = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    application.state.intel_service = IntelService(IntelStore(settings.resolved_data_dir()))
    application.add_exception_handler(IntelServiceError, intel_error_response)
    if settings.app_cors_origins:
        application.add_middleware(
            CORSMiddleware, allow_origins=settings.app_cors_origins, allow_credentials=True,
            allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type"],
            expose_headers=["Retry-After"],
        )

    @application.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path == "/api" or request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @application.exception_handler(TradingError)
    async def trading_error(request: Request, error: TradingError):
        return JSONResponse({"detail": str(error)}, status_code=error.status)

    @application.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError):
        fields = [{"field": ".".join(map(str, item["loc"])), "message": item["msg"]} for item in error.errors()]
        return JSONResponse({"detail": "请求参数无效", "fields": fields}, status_code=422)

    application.include_router(public)
    application.include_router(protected)
    application.include_router(stream)
    application.include_router(intel_router)
    dist = dist_dir if dist_dir is not None else Path(__file__).resolve().parents[1] / "frontend" / "dist"

    @application.get("/")
    async def index():
        if (dist / "index.html").is_file():
            return FileResponse(dist / "index.html")
        return {"name": "OKX 量化控制台", "health": "/api/health", "ai_context": "/api/v1/ai-context"}

    @application.get("/intel.html")
    async def intel_index():
        if (dist / "intel.html").is_file():
            return FileResponse(dist / "intel.html")
        return {"name": "OKX 市场情报与风控", "ai_context": "/api/v1/ai-context"}

    if (dist / "assets").is_dir():
        application.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")
    return application


app = create_app()


def beijing_formatter(*, access=False, use_colors=None):
    formatter = uvicorn.logging.AccessFormatter if access else uvicorn.logging.DefaultFormatter
    fmt = uvicorn.config.LOGGING_CONFIG["formatters"]["access" if access else "default"]["fmt"]
    result = formatter(fmt="%(asctime)s +08:00 " + fmt, use_colors=use_colors)
    result.formatTime = lambda record, datefmt=None: beijing_time(record.created)
    return result


def main() -> None:
    settings = Settings()
    log_config = {**uvicorn.config.LOGGING_CONFIG, "formatters": {
        "default": {"()": beijing_formatter},
        "access": {"()": beijing_formatter, "access": True},
    }}
    uvicorn.run(create_app(settings), host=settings.app_host, port=settings.app_port, proxy_headers=False,
                log_config=log_config)


if __name__ == "__main__":
    main()
