from pathlib import Path
from time import perf_counter

from intel.api import create_intel_app
from intel.backtest_engine import evaluate_window
from intel.config import IntelStore
from intel.service import IntelService

MODAL_DEPLOY_SPEC = {
    "app_name": "okx-market-intel",
    "python_version": "3.12",
    "volume_name": "okx-market-intel-data",
    "volume_path": "/data",
    "min_containers": 0,
    "scaledown_window": 120,
    "cron": {"stablecoin_check": "*/10 * * * *", "news_check": "*/15 * * * *", "full_scan": "0 * * * *"},
}

try:
    import modal
except ModuleNotFoundError as error:
    if error.name != "modal":
        raise
    modal = None

app = compute_app = None

if modal is not None:
    spec = MODAL_DEPLOY_SPEC
    app = modal.App(spec["app_name"])
    volume = modal.Volume.from_name(spec["volume_name"], create_if_missing=True)
    image = modal.Image.debian_slim(python_version=spec["python_version"]).pip_install(
        "fastapi>=0.115,<1", "httpx>=0.28,<1", "pydantic>=2.8,<3", "pydantic-settings>=2.8,<3", "uvicorn>=0.34,<1",
    ).add_local_python_source("intel", "backend")
    scale = {"image": image, "min_containers": spec["min_containers"], "scaledown_window": spec["scaledown_window"]}
    compute_app = modal.App()

    @compute_app.function(**scale, cpu=1, memory=1024, timeout=40)
    def simulate_trade_plan_batch(job: dict) -> dict:
        from backend.plan_simulator import simulate
        started = perf_counter()
        result = simulate(job, paths=1000 if "shard" in job else 4000)
        return dict(result, engine="modal", cpu_seconds=perf_counter() - started)

    @compute_app.function(**scale, cpu=1, memory=1024, timeout=40, volumes={spec["volume_path"]: volume})
    def replay_trade_plan_history(job: dict) -> dict:
        from backend.plan_simulator import replay
        started = perf_counter()
        history = IntelStore(spec["volume_path"], reload=volume.reload).read("market_history", {})
        result = replay(job, history) if history.get("frames") else {"history_missing": True}
        return dict(result, engine="modal", cpu_seconds=perf_counter() - started)

    app.include(compute_app)
    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if (dist / "intel.html").is_file():
        scale["image"] = image.add_local_dir(dist, remote_path="/root/frontend/dist")

    @app.function(**scale)
    def run_backtest_window(window: dict) -> dict:
        return evaluate_window(window)

    @app.cls(**scale, max_containers=1, volumes={spec["volume_path"]: volume}, timeout=900)
    @modal.concurrent(max_inputs=16)
    class IntelWeb:
        @modal.enter()
        async def start(self):
            self.service = IntelService(IntelStore(spec["volume_path"], commit=volume.commit, reload=volume.reload),
                                        map_fn=run_backtest_window.map)

        @modal.asgi_app()
        def web(self):
            return create_intel_app(self.service, dist_dir=Path("/root/frontend/dist"))

        @modal.method()
        async def poll(self, kind: str):
            if kind == "full":
                await self.service.refresh(scheduled=True)
            else:
                await self.service.quick_check(kind, scheduled=True)

    @app.function(**scale, schedule=modal.Cron(spec["cron"]["stablecoin_check"]))
    async def stablecoin_check():
        await IntelWeb().poll.remote.aio("stablecoin")

    @app.function(**scale, schedule=modal.Cron(spec["cron"]["news_check"]))
    async def news_check():
        await IntelWeb().poll.remote.aio("news")

    @app.function(**scale, schedule=modal.Cron(spec["cron"]["full_scan"]))
    async def full_scan():
        await IntelWeb().poll.remote.aio("full")
