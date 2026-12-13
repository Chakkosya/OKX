import asyncio
import ipaddress
import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from backend.integrations.store import AiConfig, resolve_agy_binary
from backend.okx.models import TradingError

MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
METADATA_HOSTS = {"metadata.google.internal", "metadata.goog", "instance-data"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def agy_environment(home: Path) -> dict[str, str]:
    home = home.resolve()
    home.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, HOME=str(home))
    if os.name == "nt":
        env.update(USERPROFILE=str(home), APPDATA=str(home / "AppData/Roaming"),
                   LOCALAPPDATA=str(home / "AppData/Local"))
    return env


def gemini_thinking(model: str, effort: str) -> dict:
    if effort == "auto":
        return {}
    if model.startswith("gemini-2.5"):
        budgets = {"low": 1024, "medium": 4096, "high": 8192}
        if "flash" in model:
            budgets["none"] = 0
        if effort in budgets:
            return {"thinkingConfig": {"thinkingBudget": budgets[effort]}}
    elif effort in ("low", "medium", "high") or (effort == "minimal" and "flash" in model):
        return {"thinkingConfig": {"thinkingLevel": effort.upper()}}
    raise TradingError("此 Gemini 模型不支持所选思维强度，请改用默认或调整档位", 400)


def validate_openai_base_url(url: str) -> str:
    """Validate an OpenAI-compatible base URL and block unsafe SSRF targets."""
    raw = url.strip()
    if not raw:
        raise TradingError("OpenAI 兼容接口必须填写 Base URL", 400)
    try:
        parsed = urlsplit(raw)
    except ValueError:
        raise TradingError("Base URL 格式无效", 400) from None
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        raise TradingError("Base URL 仅支持 https:// 或本地 http://", 400)
    if parsed.query or parsed.fragment:
        raise TradingError("Base URL 不能包含查询参数或片段", 400)
    if parsed.username or parsed.password:
        raise TradingError("Base URL 不允许包含内嵌账号密码", 400)
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise TradingError("Base URL 缺少主机名", 400)
    if hostname in METADATA_HOSTS or hostname.endswith(".internal"):
        raise TradingError("禁止访问内网或云元数据地址", 400)
    if scheme == "http" and hostname not in LOCAL_HOSTS:
        raise TradingError("非本机地址必须使用 https:// 协议", 400)
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_loopback:
            if hostname not in ("127.0.0.1", "::1"):
                raise TradingError("禁止访问该回环地址", 400)
        elif (
            ip.is_private
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise TradingError("禁止访问私网或云元数据 IP 地址", 400)
    return raw.rstrip("/")


def _extract_agy_text(raw_stdout: str) -> str:
    text = raw_stdout.strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
    except ValueError:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        for line in reversed(lines):
            try:
                parsed = json.loads(line)
                break
            except ValueError:
                continue
        else:
            return text
    if isinstance(parsed, str):
        return parsed.strip()
    if isinstance(parsed, dict):
        for key in ("response", "result", "text", "output", "content", "message"):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
            if isinstance(val, dict) and isinstance(val.get("text"), str):
                return val["text"].strip()
    return text


def _sanitize_detail(message: str, secrets_to_mask: tuple[str, ...]) -> str:
    cleaned = message
    for secret in secrets_to_mask:
        if secret and secret in cleaned:
            cleaned = cleaned.replace(secret, "***")
    cleaned = re.sub(r"(?i)\bBearer\s+[^\s\"',}]+", "Bearer ***", cleaned)
    cleaned = re.sub(
        r"""(?ix)(\b(?:api[ _-]?(?:key|secret)|passphrase|authorization|(?:access[ _-]?)?token|secret|password|key)\b["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;&}]+)""",
        r"\1***", cleaned)
    return re.sub(r"\b(?:sk-[\w-]{8,}|AIza[\w-]{20,})", "***", cleaned)


class AiEngine:
    """Unified AI completion engine supporting official agy CLI, Gemini API, and OpenAI-compatible APIs."""

    def __init__(self, http_client_factory: Callable[..., httpx.AsyncClient] | None = None):
        self._http_client_factory = http_client_factory or httpx.AsyncClient

    async def complete(
        self,
        config: AiConfig,
        *,
        system_prompt: str,
        user_prompt: str,
        data_dir: Path,
    ) -> dict[str, Any]:
        started = time.monotonic()
        if config.provider == "agy_cli":
            text, model_used = await self._run_agy_cli(config, system_prompt, user_prompt, data_dir)
        elif config.provider == "gemini_api":
            text, model_used = await self._run_gemini_api(config, system_prompt, user_prompt)
        elif config.provider == "openai_compatible":
            text, model_used = await self._run_openai_compatible(config, system_prompt, user_prompt)
        else:
            raise TradingError("不支持的 AI 引擎类型", 400)

        latency_ms = max(1, int((time.monotonic() - started) * 1000))
        return {
            "text": text,
            "provider": config.provider,
            "model": model_used,
            "latency_ms": latency_ms,
        }

    async def test_connection(self, config: AiConfig, *, data_dir: Path) -> dict[str, Any]:
        started = time.monotonic()
        try:
            result = await self.complete(
                config,
                system_prompt="You are a concise health-check responder. Reply with OK.",
                user_prompt="Reply with OK only.",
                data_dir=data_dir,
            )
            return {
                "ok": True,
                "provider": result["provider"],
                "model": result["model"],
                "latency_ms": result["latency_ms"],
                "reply_preview": _sanitize_detail(result["text"], (config.api_key,))[:160],
                "detail": "AI 引擎连接成功",
            }
        except TradingError as error:
            latency_ms = max(1, int((time.monotonic() - started) * 1000))
            return {
                "ok": False,
                "provider": config.provider,
                "model": config.model,
                "latency_ms": latency_ms,
                "reply_preview": "",
                "detail": _sanitize_detail(str(error), (config.api_key,)),
            }

    async def _run_agy_cli(
        self,
        config: AiConfig,
        system_prompt: str,
        user_prompt: str,
        data_dir: Path,
    ) -> tuple[str, str]:
        binary = resolve_agy_binary(config.agy_binary_path)
        if binary is None:
            raise TradingError(
                "找不到 AGY，请检查自定义路径或更新到内置 AGY 的镜像",
                400,
            )
        model = config.model.strip()
        if model and not MODEL_NAME_RE.match(model):
            raise TradingError("模型名称格式无效", 400)

        prompt = f"{system_prompt.strip()}\n\n{user_prompt.strip()}".strip()
        args = [binary, "-p", prompt, "--output-format", "json", "--disable-slash-commands"]
        if config.reasoning_effort != "auto":
            if config.reasoning_effort == "minimal":
                raise TradingError("AGY 不支持 minimal，请选择低或默认", 400)
            args.extend(["--effort", config.reasoning_effort])
        if model:
            args.extend(["--model", model])

        env = agy_environment(data_dir / "agy-home")
        if config.api_key:
            env["GEMINI_API_KEY"] = config.api_key

        try:
            proc = await asyncio.create_subprocess_exec(
                *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env=env, cwd=env["HOME"],
            )
        except OSError:
            raise TradingError("AGY 进程无法启动，请检查运行环境和可执行路径", 502) from None
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(), timeout=float(config.timeout_seconds),
            )
        except asyncio.CancelledError:
            proc.kill()
            await proc.wait()
            raise
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise TradingError("agy CLI 调用超时，请稍后重试或增大超时时间", 504) from None

        stdout_text = stdout_bytes.decode("utf-8", errors="replace")
        stderr_text = stderr_bytes.decode("utf-8", errors="replace")
        if proc.returncode != 0:
            hint = _sanitize_detail(stderr_text.strip().splitlines()[-1] if stderr_text.strip() else "", (config.api_key,))
            suffix = f"：{hint[:120]}" if hint else ""
            raise TradingError(f"agy CLI 调用失败，请检查登录状态或模型配置{suffix}", 502)

        text = _extract_agy_text(stdout_text)
        if not text:
            raise TradingError("agy CLI 未返回有效内容", 502)
        return text, model or "agy-default"

    async def _run_gemini_api(
        self,
        config: AiConfig,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[str, str]:
        api_key = config.api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
        if not api_key:
            raise TradingError("请先配置 Gemini API Key", 400)
        model = config.model.strip() or "gemini-2.5-flash"
        if not MODEL_NAME_RE.match(model):
            raise TradingError("Gemini 模型名称格式无效", 400)

        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {**gemini_thinking(model, config.reasoning_effort)},
        }
        try:
            async with self._http_client_factory(timeout=float(config.timeout_seconds)) as http:
                response = await http.post(
                    endpoint,
                    headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                    json=body,
                )
                response.raise_for_status()
                data = response.json()
        except httpx.TimeoutException:
            raise TradingError("Gemini API 请求超时", 504) from None
        except httpx.HTTPStatusError as exc:
            hint = "请检查模型名称与思维强度" if exc.response.status_code == 400 else "请检查密钥、网络或额度"
            raise TradingError(f"Gemini HTTP {exc.response.status_code} · {hint}", 502) from None
        except (httpx.HTTPError, ValueError):
            raise TradingError("Gemini API 请求失败，请检查 API Key 或模型名称", 502) from None

        candidates = data.get("candidates") if isinstance(data, dict) else None
        if not isinstance(candidates, list) or not candidates:
            raise TradingError("Gemini API 未返回候选结果", 502)
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "\n".join(
            part.get("text", "") for part in parts if isinstance(part, dict) and not part.get("thought")
            and isinstance(part.get("text"), str)
        ).strip()
        if not text:
            raise TradingError("Gemini API 返回内容为空", 502)
        return text, model

    async def _run_openai_compatible(
        self,
        config: AiConfig,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[str, str]:
        base_url = validate_openai_base_url(config.base_url or "https://api.openai.com/v1")
        model = config.model.strip()
        if not model:
            raise TradingError("请先填写 OpenAI 兼容模型名称", 400)
        parsed = urlsplit(base_url)
        is_local = (parsed.hostname or "").lower() in LOCAL_HOSTS
        if not config.api_key and not is_local:
            raise TradingError("非本机 OpenAI 兼容接口必须填写 API Key", 400)

        official = parsed.hostname == "api.openai.com"
        if official and not parsed.path:
            base_url += "/v1"
        responses = base_url.endswith("/responses") or (official and base_url.endswith("/v1"))
        suffix = "/responses" if responses else "/chat/completions"
        endpoint = base_url if base_url.endswith(suffix) else base_url + suffix
        headers = {"Content-Type": "application/json"}
        if config.api_key:
            headers["Authorization"] = f"Bearer {config.api_key}"
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if responses:
            body = {"model": model, "instructions": system_prompt, "input": user_prompt, "store": False}
        if config.reasoning_effort != "auto":
            if responses:
                body["reasoning"] = {"effort": config.reasoning_effort}
            else:
                body["reasoning_effort"] = config.reasoning_effort
        try:
            async with self._http_client_factory(timeout=float(config.timeout_seconds)) as http:
                response = await http.post(endpoint, headers=headers, json=body)
                response.raise_for_status()
                data = response.json()
        except httpx.TimeoutException:
            raise TradingError("OpenAI 兼容接口请求超时", 504) from None
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            try:
                err = exc.response.json().get("error") or {}
                code = err.get("code") or err.get("type")
            except (ValueError, AttributeError):
                code = None
            hint = {400: "请求参数或模型接口不兼容", 401: "认证失败，请核对项目密钥",
                    403: "项目权限或地区限制", 404: "模型不可用或端点路径有误",
                    429: "请求频率或额度受限"}.get(status, "上游服务异常")
            if code in ("insufficient_quota", "credit_balance_exhausted", "billing_hard_limit_reached"):
                hint = "API 可用额度不足，请检查项目账单"
            if status == 400 and config.reasoning_effort != "auto":
                hint = "请检查模型支持的思维强度，可改用默认档位测试"
            if code == "model_not_found":
                hint = "模型不存在或当前项目无权访问"
            if not isinstance(code, str) or not re.fullmatch(r"[a-z_]{3,60}", code):
                code = ""
            raise TradingError(_sanitize_detail(f"OpenAI HTTP {status} {code} · {hint}", (config.api_key,)), 502) from None
        except httpx.HTTPError:
            raise TradingError("无法连接 AI 服务，请检查网络、代理或 TLS 证书", 502) from None
        except ValueError:
            raise TradingError("AI 端点未返回 JSON，请核对 API 路径", 502) from None

        if not isinstance(data, dict):
            raise TradingError("AI 端点响应格式有误，请核对接口地址", 502)
        if responses:
            text = "\n".join(part["text"] for item in data.get("output") or [] if isinstance(item, dict) and item.get("type") == "message"
                             for part in item.get("content") or [] if isinstance(part, dict) and part.get("type") == "output_text" and isinstance(part.get("text"), str))
            if not text.strip():
                raise TradingError("Responses API 未返回文本，请检查模型与输出状态", 502)
            return text.strip(), model

        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices:
            raise TradingError("OpenAI 兼容接口未返回有效选项", 502)
        content = choices[0].get("message", {}).get("content", "")
        if isinstance(content, list):
            content = "\n".join(
                item.get("text", "") for item in content if isinstance(item, dict) and isinstance(item.get("text"), str)
            )
        if not isinstance(content, str) or not content.strip():
            raise TradingError("OpenAI 兼容接口返回内容为空", 502)
        return content.strip(), model
