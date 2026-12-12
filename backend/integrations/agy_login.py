import asyncio
import importlib.util
import os
import re
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from backend.integrations.ai_engine import resolve_agy_binary
from backend.okx.models import TradingError

URL_RE = re.compile(r"https://[^\s\"'<>]+")


class AgyLoginManager:
    """Probes official agy CLI environment and manages controlled OAuth login sessions."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.agy_home = data_dir / "agy-home"
        self.process: asyncio.subprocess.Process | None = None
        self.reader_task: asyncio.Task[None] | None = None
        self.state: str = "idle"
        self.auth_url: str = ""
        self.output_excerpt: str = ""
        self.message: str = ""
        self.started_at: float | None = None

    def _has_credentials(self) -> tuple[bool, str]:
        for root in (self.agy_home / ".gemini", Path.home() / ".gemini"):
            if root.is_dir():
                for item in root.iterdir():
                    if item.is_file() and item.stat().st_size > 0:
                        return True, str(root)
        return False, str(self.agy_home / ".gemini")

    async def _probe_version(self, binary: str) -> str:
        try:
            proc = await asyncio.create_subprocess_exec(
                binary, "--version",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=3.0)
            text = (stdout or stderr).decode("utf-8", errors="replace").strip()
            return text.splitlines()[0][:80] if text else ""
        except (OSError, TimeoutError):
            return ""

    async def status(self, binary_path: str = "agy") -> dict[str, Any]:
        binary = resolve_agy_binary(binary_path)
        version = await self._probe_version(binary) if binary else ""
        has_creds, creds_dir = self._has_credentials()
        env_auth = any(bool(os.getenv(var)) for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "AGY_ADC_AUTH"))
        try:
            sdk_installed = importlib.util.find_spec("google.antigravity") is not None
        except ModuleNotFoundError:
            sdk_installed = False
        return {
            "binary_path": binary_path,
            "installed": binary is not None,
            "resolved_binary": binary or "",
            "version": version,
            "agy_home": str(self.agy_home),
            "credentials_dir": creds_dir,
            "logged_in": has_creds or env_auth,
            "credentials_detected": has_creds,
            "env_auth_detected": env_auth,
            "sdk_installed": sdk_installed,
            "session": self.session_view(),
        }

    def session_view(self) -> dict[str, Any]:
        running = self.process is not None and self.process.returncode is None
        return {
            "state": self.state,
            "running": running,
            "auth_url": self.auth_url,
            "output_excerpt": self.output_excerpt,
            "message": self.message,
        }

    async def _read_output(self, proc: asyncio.subprocess.Process) -> None:
        chunks: list[str] = []
        assert proc.stdout is not None
        try:
            while True:
                raw = await proc.stdout.read(512)
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace")
                chunks.append(text)
                joined = "".join(chunks)[-1200:]
                self.output_excerpt = joined[-600:]
                match = URL_RE.search(joined)
                if match and not self.auth_url:
                    self.auth_url = match.group(0)
                    if self.state in ("idle", "awaiting_url"):
                        self.state = "awaiting_code"
                        self.message = "请在浏览器打开授权链接完成登录，如终端提示授权码请在下方回填"
            code = await proc.wait()
            if self.state != "cancelled":
                if code == 0:
                    self.state = "completed"
                    self.message = "agy 登录会话已完成"
                else:
                    self.state = "failed"
                    self.message = f"agy 登录进程退出（exit={code}），请检查网络或改用 Gemini / OpenAI API Key"
        except asyncio.CancelledError:
            raise
        except OSError as error:
            if self.state != "cancelled":
                self.state = "failed"
                self.message = f"读取 agy 输出失败：{error}"

    async def start(self, binary_path: str = "agy") -> dict[str, Any]:
        binary = resolve_agy_binary(binary_path)
        if binary is None:
            raise TradingError(
                "当前环境未安装 agy CLI，请在宿主机安装登录后挂载凭证目录，或切换 Gemini API / OpenAI 兼容接口",
                400,
            )
        await self.cancel()
        self.agy_home.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["HOME"] = str(self.agy_home)
        env["NO_BROWSER"] = "1"
        self.state = "awaiting_url"
        self.auth_url = ""
        self.output_excerpt = ""
        self.message = "正在启动 agy 官方登录流程…"
        self.started_at = time.monotonic()
        self.process = await asyncio.create_subprocess_exec(
            binary,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        self.reader_task = asyncio.create_task(self._read_output(self.process))
        for _ in range(10):
            if self.auth_url or self.state in ("completed", "failed"):
                break
            await asyncio.sleep(0.1)
        return self.session_view()

    async def submit_code(self, code: str) -> dict[str, Any]:
        cleaned = code.replace("\r", "").replace("\n", "").strip()
        if not cleaned:
            raise TradingError("请填写授权码", 400)
        if self.process is None or self.process.returncode is not None or self.process.stdin is None:
            raise TradingError("当前没有运行中的 agy 登录会话", 409)
        self.process.stdin.write((cleaned + "\n").encode("utf-8"))
        await self.process.stdin.drain()
        self.message = "已提交授权码，正在等待 agy 完成校验…"
        for _ in range(15):
            if self.state in ("completed", "failed"):
                break
            await asyncio.sleep(0.1)
        return self.session_view()

    async def cancel(self) -> dict[str, Any]:
        self.state = "cancelled" if self.process is not None else "idle"
        if self.process is not None and self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), timeout=2.0)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()
        if self.reader_task is not None:
            self.reader_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.reader_task
            self.reader_task = None
        self.process = None
        if self.state == "cancelled":
            self.message = "已取消 agy 登录会话"
        return self.session_view()

    async def close(self) -> None:
        await self.cancel()
