import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import shutil
import tempfile
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from backend.config import Settings

OkxTarget = Literal["demo", "live"]
TradingMode = Literal["paper", "shadow", "okx_demo", "okx_live"]
AiProvider = Literal["agy_cli", "gemini_api", "openai_compatible"]
ReasoningEffort = Literal["auto", "none", "minimal", "low", "medium", "high", "xhigh", "max"]
AiExecutionMode = Literal["advisory", "auto"]

ENC_PREFIX = "enc:v1:"


def resolve_agy_binary(binary_path: str) -> str | None:
    candidate = (binary_path or "agy").strip()
    found = shutil.which(candidate)
    if found or candidate != "agy":
        return found
    home = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
    for path in (home / ".local/bin/agy", local / "agy/bin/agy.exe", home / ".gemini/bin/agy.exe"):
        if path.is_file():
            return str(path)
    return None


def mask_secret(value: str) -> str:
    """Return a non-reversible masked preview of a secret string."""
    if not value:
        return ""
    if len(value) < 8:
        return "****"
    return f"***{value[-4:]}"


def is_blank_or_masked(value: str | None) -> bool:
    """Return True when a submitted secret field should preserve the existing stored value."""
    if value is None:
        return True
    stripped = value.strip()
    return stripped == "" or stripped.startswith("***") or stripped == "****"


def atomic_write_json(path: Path, data: Any) -> None:
    """Atomically write JSON to disk with restrictive POSIX permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as handle:
            tmp_path = handle.name
            json.dump(data, handle, default=str, allow_nan=False, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if _b64e(raw) != text:
        raise ValueError("Invalid Base64URL encoding")
    return raw


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks: list[bytes] = []
    counter = 0
    remaining = length
    while remaining > 0:
        block = hmac.digest(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256)
        blocks.append(block[:remaining])
        remaining -= len(block)
        counter += 1
    return b"".join(blocks)


def encrypt_secret(plaintext: str, master_key: bytes) -> str:
    """Encrypt a secret using SHA-256-CTR + Encrypt-then-MAC HMAC-SHA256."""
    if not plaintext:
        return ""
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    enc_key = hmac.digest(master_key, salt + b":enc", hashlib.sha256)
    mac_key = hmac.digest(master_key, salt + b":mac", hashlib.sha256)
    raw = plaintext.encode("utf-8")
    stream = _keystream(enc_key, nonce, len(raw))
    ciphertext = bytes(a ^ b for a, b in zip(raw, stream))
    mac = hmac.digest(mac_key, ENC_PREFIX.encode("ascii") + salt + nonce + ciphertext, hashlib.sha256)
    return f"{ENC_PREFIX}{_b64e(salt)}:{_b64e(nonce)}:{_b64e(ciphertext)}:{_b64e(mac)}"


def decrypt_secret(token: str, master_key: bytes) -> str:
    """Verify MAC and decrypt an encrypted secret token."""
    if not token:
        return ""
    if not token.startswith(ENC_PREFIX):
        raise ValueError("Unsupported encrypted secret format")
    parts = token[len(ENC_PREFIX):].split(":")
    if len(parts) != 4:
        raise ValueError("Malformed encrypted secret payload")
    try:
        salt, nonce, ciphertext, mac = (_b64d(part) for part in parts)
    except (ValueError, binascii.Error) as error:
        raise ValueError("Invalid base64 in encrypted secret") from error
    enc_key = hmac.digest(master_key, salt + b":enc", hashlib.sha256)
    mac_key = hmac.digest(master_key, salt + b":mac", hashlib.sha256)
    expected_mac = hmac.digest(mac_key, ENC_PREFIX.encode("ascii") + salt + nonce + ciphertext, hashlib.sha256)
    if not hmac.compare_digest(expected_mac, mac):
        raise ValueError("Encrypted secret MAC verification failed")
    stream = _keystream(enc_key, nonce, len(ciphertext))
    plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream))
    return plaintext.decode("utf-8")


@dataclass
class OkxSlot:
    api_key: str = ""
    api_secret: str = ""
    passphrase: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_secret and self.passphrase)

    def clear(self) -> None:
        self.api_key = ""
        self.api_secret = ""
        self.passphrase = ""


@dataclass
class AiConfig:
    provider: AiProvider = "agy_cli"
    model: str = ""
    reasoning_effort: ReasoningEffort = "auto"
    base_url: str = ""
    api_key: str = ""
    agy_binary_path: str = "agy"
    timeout_seconds: int = 45
    execution_mode: AiExecutionMode = "advisory"
    allow_live_auto: bool = False


@dataclass
class IntegrationState:
    okx_demo: OkxSlot = field(default_factory=OkxSlot)
    okx_live: OkxSlot = field(default_factory=OkxSlot)
    okx_demo_cleared: bool = False
    okx_live_cleared: bool = False
    active_mode: TradingMode | None = None
    voters: list[AiConfig] = field(default_factory=list)
    backup: AiConfig | None = None
    review_mode: Literal["balanced", "strict"] = "balanced"
    decision_timeout_seconds: int = 0
    tool_timeout_seconds: int = 60
    modal_budget_usd: float = 30
    voting: bool = False
    auto_wake: bool = True
    modal_token_id: str = ""
    modal_token_secret: str = ""
    modal_workspace: str = ""
    strategy_prompt: str = ""
    trading_profile: str = "balanced"
    modal_enabled: bool = False
    modal_app: str = "okx-market-intel"
    ai: AiConfig = field(default_factory=AiConfig)
    ai_risk_gate_enabled: bool | None = None


def trading_profile(name):
    steady, active = name == "steady", name == "active"
    return dict(
        limits=dict(max_leverage_major=2 if steady else 3, max_leverage_alt=2,
                    max_risk_pct_equity=.5 if steady else 1, max_portfolio_risk_pct=2 if steady else 4,
                    profit_lock_trigger_pct=2 if steady else 0, min_net_rr=1.5 if steady else 1.3 if active else 1.4,
                    max_hit_sl_prob=.75 if active else .70, require_positive_ev=not active),
        intel=dict(majors_only=steady, min_confidence_threshold=.52 if active else .58,
                   ai_fallback_top_k=3 if active else 2),
        strategy_prompt={
            "steady": "专注主流龙头，顺日线趋势等 4H 回踩企稳。市场广度转弱或交易拥挤时避免追涨杀跌。",
            "balanced": "结合市场广度、资金轮动和多周期方向比较流动性与相对强弱。优先顺势回踩或有量价确认的突破。",
            "active": "主动寻找强势突破、区间波段和企稳反弹。负期望也要交代代价与证据，避免在极端拥挤时追价。",
        }[name],
    )


class IntegrationStore:
    """Encrypted persistence for OKX dual-slot credentials, AI engine config, and runtime mode."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.data_dir = settings.resolved_data_dir()
        self.path = self.data_dir / "integrations.json"
        self.master_key = self._derive_master_key()
        self.state = self._load()

    def _derive_master_key(self) -> bytes:
        for secret in (self.settings.app_session_secret, self.settings.app_access_token):
            if secret and secret.get_secret_value():
                return hashlib.sha256(b"okx-quant-integrations:" + secret.get_secret_value().encode("utf-8")).digest()
        key_file = self.data_dir / ".master.key"
        if key_file.is_file():
            raw = key_file.read_text(encoding="utf-8").strip()
            if raw:
                return hashlib.sha256(raw.encode("utf-8")).digest()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_hex(32)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.data_dir, prefix=".master.", suffix=".tmp", delete=False,
            ) as handle:
                tmp_path = handle.name
                handle.write(generated)
            if os.name == "posix":
                os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, key_file)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        return hashlib.sha256(generated.encode("utf-8")).digest()

    def _decrypt_optional(self, value: Any) -> str:
        if not isinstance(value, str) or not value:
            return ""
        try:
            return decrypt_secret(value, self.master_key)
        except ValueError:
            return ""

    def _load(self) -> IntegrationState:
        if not self.path.is_file():
            return IntegrationState()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return IntegrationState()
        if not isinstance(raw, dict):
            return IntegrationState()

        okx_raw = raw.get("okx") if isinstance(raw.get("okx"), dict) else {}
        demo_raw = okx_raw.get("demo") if isinstance(okx_raw.get("demo"), dict) else {}
        live_raw = okx_raw.get("live") if isinstance(okx_raw.get("live"), dict) else {}
        ai_raw = raw.get("ai") if isinstance(raw.get("ai"), dict) else {}

        active_mode = raw.get("active_mode")
        if active_mode not in ("paper", "shadow", "okx_demo", "okx_live"):
            active_mode = None

        provider = ai_raw.get("provider")
        if provider not in ("agy_cli", "gemini_api", "openai_compatible"):
            provider = "agy_cli"
        execution_mode = ai_raw.get("execution_mode")
        if execution_mode not in ("advisory", "auto"):
            execution_mode = "advisory"
        timeout = ai_raw.get("timeout_seconds", 45)
        if not isinstance(timeout, int) or isinstance(timeout, bool):
            timeout = 45
        timeout = max(5, min(600, timeout))

        gate_raw = raw.get("ai_risk_gate_enabled")
        ai_risk_gate_enabled = gate_raw if isinstance(gate_raw, bool) else None

        return IntegrationState(
            okx_demo=OkxSlot(
                api_key=self._decrypt_optional(demo_raw.get("api_key")),
                api_secret=self._decrypt_optional(demo_raw.get("api_secret")),
                passphrase=self._decrypt_optional(demo_raw.get("passphrase")),
            ),
            okx_live=OkxSlot(
                api_key=self._decrypt_optional(live_raw.get("api_key")),
                api_secret=self._decrypt_optional(live_raw.get("api_secret")),
                passphrase=self._decrypt_optional(live_raw.get("passphrase")),
            ),
            okx_demo_cleared=bool(okx_raw.get("demo_cleared", False)),
            okx_live_cleared=bool(okx_raw.get("live_cleared", False)),
            active_mode=active_mode,
            modal_token_id=self._decrypt_optional(raw.get("modal_token_id")),
            modal_token_secret=self._decrypt_optional(raw.get("modal_token_secret")),
            modal_workspace=raw.get("modal_workspace", ""),
            decision_timeout_seconds=raw.get("decision_timeout_seconds", 0),
            tool_timeout_seconds=raw.get("tool_timeout_seconds", 60),
            strategy_prompt=raw.get("strategy_prompt", ""),
            trading_profile=raw.get("trading_profile", "balanced"),
            voters=[AiConfig(**{**row, "api_key": self._decrypt_optional(row.get("api_key"))})
                    for row in raw.get("voters", [])],
            backup=AiConfig(**{**raw["backup"], "api_key": self._decrypt_optional(raw["backup"].get("api_key"))})
                   if raw.get("backup") else None,
            review_mode=raw.get("review_mode", "balanced"), modal_budget_usd=raw.get("modal_budget_usd", 30),
            voting=raw.get("voting", False), auto_wake=raw.get("auto_wake", True),
            modal_enabled=raw.get("modal_enabled", False), modal_app=raw.get("modal_app", "okx-market-intel"),
            ai=AiConfig(
                provider=provider,
                model=str(ai_raw.get("model") or ""),
                reasoning_effort=ai_raw.get("reasoning_effort", "auto"),
                base_url=str(ai_raw.get("base_url") or ""),
                api_key=self._decrypt_optional(ai_raw.get("api_key")),
                agy_binary_path=str(ai_raw.get("agy_binary_path") or "agy") or "agy",
                timeout_seconds=timeout,
                execution_mode=execution_mode,
                allow_live_auto=bool(ai_raw.get("allow_live_auto", False)),
            ),
            ai_risk_gate_enabled=ai_risk_gate_enabled,
        )

    def save(self) -> None:
        payload = {
            "version": 1,
            "modal_token_id": encrypt_secret(self.state.modal_token_id, self.master_key),
            "modal_token_secret": encrypt_secret(self.state.modal_token_secret, self.master_key),
            "modal_workspace": self.state.modal_workspace,
            "backup": {**asdict(self.state.backup), "api_key": encrypt_secret(self.state.backup.api_key, self.master_key)}
                      if self.state.backup else None,
            "voters": [{**asdict(v), "api_key": encrypt_secret(v.api_key, self.master_key)} for v in self.state.voters],
            **self.options(),
            "active_mode": self.state.active_mode,
            "ai_risk_gate_enabled": self.state.ai_risk_gate_enabled,
            "okx": {
                "demo_cleared": self.state.okx_demo_cleared,
                "live_cleared": self.state.okx_live_cleared,
                "demo": {
                    "api_key": encrypt_secret(self.state.okx_demo.api_key, self.master_key),
                    "api_secret": encrypt_secret(self.state.okx_demo.api_secret, self.master_key),
                    "passphrase": encrypt_secret(self.state.okx_demo.passphrase, self.master_key),
                },
                "live": {
                    "api_key": encrypt_secret(self.state.okx_live.api_key, self.master_key),
                    "api_secret": encrypt_secret(self.state.okx_live.api_secret, self.master_key),
                    "passphrase": encrypt_secret(self.state.okx_live.passphrase, self.master_key),
                },
            },
            "ai": {
                "provider": self.state.ai.provider,
                "model": self.state.ai.model,
                "reasoning_effort": self.state.ai.reasoning_effort,
                "base_url": self.state.ai.base_url,
                "api_key": encrypt_secret(self.state.ai.api_key, self.master_key),
                "agy_binary_path": self.state.ai.agy_binary_path,
                "timeout_seconds": self.state.ai.timeout_seconds,
                "execution_mode": self.state.ai.execution_mode,
                "allow_live_auto": self.state.ai.allow_live_auto,
            },
        }
        atomic_write_json(self.path, payload)

    def _env_okx_slot(self, target: OkxTarget) -> OkxSlot | None:
        if not self.settings.okx_credentials_configured:
            return None
        if (target == "demo") != self.settings.okx_simulated:
            return None
        return OkxSlot(
            api_key=self.settings.okx_api_key.get_secret_value(),
            api_secret=self.settings.okx_api_secret.get_secret_value(),
            passphrase=self.settings.okx_passphrase.get_secret_value(),
        )

    def effective_okx_credentials(self, target: OkxTarget) -> OkxSlot:
        slot = self.state.okx_demo if target == "demo" else self.state.okx_live
        if slot.configured:
            return slot
        cleared = self.state.okx_demo_cleared if target == "demo" else self.state.okx_live_cleared
        if not cleared:
            env_slot = self._env_okx_slot(target)
            if env_slot is not None:
                return env_slot
        return OkxSlot()

    def preview_okx(self, target: OkxTarget, patch: dict) -> OkxSlot:
        slot = replace(self.state.okx_demo if target == "demo" else self.state.okx_live)
        if not any(not is_blank_or_masked(value) for value in patch.values()):
            return self.effective_okx_credentials(target)
        self._apply_slot_patch(slot, patch, fallback=self.effective_okx_credentials(target))
        return slot

    def okx_source(self, target: OkxTarget) -> Literal["ui", "env", "none"]:
        slot = self.state.okx_demo if target == "demo" else self.state.okx_live
        if slot.configured:
            return "ui"
        cleared = self.state.okx_demo_cleared if target == "demo" else self.state.okx_live_cleared
        if not cleared and self._env_okx_slot(target) is not None:
            return "env"
        return "none"

    def effective_ai_risk_gate_enabled(self) -> bool:
        if self.state.ai_risk_gate_enabled is not None:
            return self.state.ai_risk_gate_enabled
        return self.settings.ai_risk_gate_enabled

    def is_ai_configured(self, *, agy_available: bool | None = None) -> bool:
        ai = self.state.ai
        if ai.provider == "agy_cli":
            if agy_available is not None:
                return agy_available
            return resolve_agy_binary(ai.agy_binary_path) is not None
        if ai.provider == "gemini_api":
            return bool(ai.api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
        if ai.provider == "openai_compatible":
            return bool(ai.model.strip() and (ai.api_key or ai.base_url.startswith(("http://localhost", "http://127.0.0.1"))))
        return False

    def update_okx(
        self,
        *,
        demo: dict[str, str | None] | None = None,
        live: dict[str, str | None] | None = None,
        clear_demo: bool = False,
        clear_live: bool = False,
    ) -> None:
        if clear_demo:
            self.state.okx_demo.clear()
            self.state.okx_demo_cleared = True
        elif demo is not None:
            self._apply_slot_patch(self.state.okx_demo, demo, fallback=self._env_okx_slot("demo") if not self.state.okx_demo_cleared else None)
            if self.state.okx_demo.configured:
                self.state.okx_demo_cleared = False

        if clear_live:
            self.state.okx_live.clear()
            self.state.okx_live_cleared = True
        elif live is not None:
            self._apply_slot_patch(self.state.okx_live, live, fallback=self._env_okx_slot("live") if not self.state.okx_live_cleared else None)
            if self.state.okx_live.configured:
                self.state.okx_live_cleared = False
        self.save()

    @staticmethod
    def _apply_slot_patch(slot: OkxSlot, patch: dict[str, str | None], *, fallback: OkxSlot | None) -> None:
        updated = False
        for attr in ("api_key", "api_secret", "passphrase"):
            candidate = patch.get(attr)
            if not is_blank_or_masked(candidate):
                setattr(slot, attr, candidate.strip())
                updated = True
        if updated and fallback is not None:
            for attr in ("api_key", "api_secret", "passphrase"):
                if not getattr(slot, attr):
                    setattr(slot, attr, getattr(fallback, attr))

    def modal_credentials(self):
        if self.state.modal_token_id and self.state.modal_token_secret:
            return self.state.modal_token_id, self.state.modal_token_secret
        return None

    def options(self):
        return {k: getattr(self.state, k) for k in ("voting", "auto_wake", "modal_enabled", "modal_app", "review_mode",
                                                   "decision_timeout_seconds", "tool_timeout_seconds",
                                                   "modal_budget_usd", "strategy_prompt", "trading_profile")}

    def update_ai(
        self,
        *,
        provider: AiProvider | None = None,
        model: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        clear_api_key: bool = False,
        agy_binary_path: str | None = None,
        timeout_seconds: int | None = None,
        execution_mode: AiExecutionMode | None = None,
        allow_live_auto: bool | None = None,
        ai_risk_gate_enabled: bool | None = None,
        voters=None, clear_backup=False, **options,
    ) -> None:
        ai = self.state.ai
        if clear_backup:
            self.state.backup = None
        if voters is not None:
            self.state.voters = voters
        for key, value in options.items():
            if value is not None:
                setattr(self.state, key, value)
        if (provider and ai.provider != provider) or (base_url is not None and ai.base_url != base_url):
            ai.api_key = ""
        if provider is not None and provider != ai.provider:
            ai.provider = provider
            ai.reasoning_effort = "auto"
        if reasoning_effort is not None:
            ai.reasoning_effort = reasoning_effort
        if model is not None:
            ai.model = model.strip()
        if base_url is not None:
            ai.base_url = base_url.strip()
        if clear_api_key:
            ai.api_key = ""
        elif not is_blank_or_masked(api_key):
            ai.api_key = api_key.strip()
        if agy_binary_path is not None:
            ai.agy_binary_path = agy_binary_path.strip() or "agy"
        if timeout_seconds is not None:
            ai.timeout_seconds = max(5, min(600, timeout_seconds))
        if execution_mode is not None:
            ai.execution_mode = execution_mode
        if allow_live_auto is not None:
            ai.allow_live_auto = allow_live_auto
        if ai_risk_gate_enabled is not None:
            self.state.ai_risk_gate_enabled = ai_risk_gate_enabled
        self.save()

    def set_active_mode(self, mode: TradingMode) -> None:
        self.state.active_mode = mode
        self.save()

    def _slot_view(self, target: OkxTarget) -> dict[str, Any]:
        effective = self.effective_okx_credentials(target)
        return {
            "configured": effective.configured,
            "source": self.okx_source(target),
            "api_key_masked": mask_secret(effective.api_key),
            "api_secret_masked": mask_secret(effective.api_secret),
            "passphrase_masked": mask_secret(effective.passphrase),
        }

    def public_view(self, *, active_mode: str, agy_installed: bool) -> dict[str, Any]:
        ai = self.state.ai
        effective_gemini_env = bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
        return {
            "active_mode": active_mode,
            "backup": {**{k: v for k, v in asdict(self.state.backup).items() if k != "api_key"},
                       "api_key_masked": mask_secret(self.state.backup.api_key)} if self.state.backup else None,
            **self.options(),
            "voters": [dict(provider=v.provider, model=v.model, reasoning_effort=v.reasoning_effort,
                            base_url=v.base_url, agy_binary_path=v.agy_binary_path,
                            api_key_masked=mask_secret(v.api_key), timeout_seconds=v.timeout_seconds)
                       for v in self.state.voters],
            "live_ui_locked": self.settings.okx_live_ui_locked,
            "persisted": self.path.is_file(),
            "okx": {
                "demo": self._slot_view("demo"),
                "live": self._slot_view("live"),
            },
            "ai": {
                "provider": ai.provider,
                "model": ai.model,
                "reasoning_effort": ai.reasoning_effort,
                "base_url": ai.base_url,
                "api_key_configured": bool(ai.api_key) or (ai.provider == "gemini_api" and effective_gemini_env),
                "api_key_masked": mask_secret(ai.api_key),
                "agy_binary_path": ai.agy_binary_path,
                "timeout_seconds": ai.timeout_seconds,
                "execution_mode": ai.execution_mode,
                "allow_live_auto": ai.allow_live_auto,
                "configured": self.is_ai_configured(agy_available=agy_installed),
            },
            "ai_risk_gate_enabled": self.effective_ai_risk_gate_enabled(),
        }
