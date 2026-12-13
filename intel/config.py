import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator


Preset = Literal["conservative", "balanced", "active"]


class MacroEvent(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex)
    title: str = Field(min_length=1)
    timestamp: AwareDatetime
    impact: Literal["HIGH", "MEDIUM", "LOW"] = "HIGH"
    source: str = "custom"

    @field_validator("timestamp")
    @classmethod
    def utc_time(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


SECRET_FIELDS = {
    "telegram": "telegram_bot_token",
    "feishu": "feishu_webhook_url",
    "dingtalk": "dingtalk_webhook_url",
    "generic": "generic_webhook_url",
}


def _validate_external_https_url(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    parsed = urlsplit(value)
    host = parsed.hostname
    if parsed.scheme != "https" or not host:
        raise ValueError("仅允许填写公网 HTTPS 地址")
    normalized = host.rstrip(".").lower()
    if normalized == "localhost" or normalized.endswith((".localhost", ".local", ".internal")):
        raise ValueError("仅允许填写公网 HTTPS 地址")
    try:
        ip = ip_address(normalized.strip("[]"))
    except ValueError:
        return value
    if not ip.is_global:
        raise ValueError("仅允许填写公网 HTTPS 地址")
    return value


class Notifications(BaseModel):
    enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    feishu_webhook_url: str = ""
    dingtalk_webhook_url: str = ""
    generic_webhook_url: str = ""
    notify_on_open: bool = True
    notify_on_close: bool = True
    notify_on_position: bool = True
    notify_on_approval: bool = True
    notify_on_circuit_breaker: bool = True
    notify_on_error: bool = True
    notify_on_red_light: bool = True
    notify_on_depeg: bool = True
    notify_on_black_swan: bool = True
    notify_on_signal: bool = False

    @property
    def channels(self) -> list[str]:
        return [channel for channel, field in SECRET_FIELDS.items()
                if getattr(self, field) and (channel != "telegram" or self.telegram_chat_id.strip())]

    @field_validator("feishu_webhook_url", "dingtalk_webhook_url", "generic_webhook_url")
    @classmethod
    def validate_webhook_url(cls, value: str) -> str:
        return _validate_external_https_url(value)


class IntelConfig(BaseModel):
    majors_only: bool = False
    major_symbols: list[str] = Field(default_factory=lambda: [
        f"{coin}-USDT-SWAP" for coin in "BTC ETH SOL BNB XRP DOGE ADA AVAX".split()
    ])
    ai_fallback_top_k: int = Field(2, ge=0, le=5)
    news_blackout_enabled: bool = True
    news_blackout_hours: float = Field(6.0, ge=1, le=24)
    news_emergency_exit: bool = False
    dismissed_news_ids: dict[str, float] = Field(default_factory=dict)
    preset: Preset | Literal["custom"] = "balanced"
    universe_size: int = Field(40, ge=15, le=50)
    min_listing_days: int = Field(180, ge=0)
    min_avg_daily_volume_musd: float = Field(20.0, ge=0, allow_inf_nan=False)
    max_candidates: int = Field(8, ge=1, le=10)
    min_confidence_threshold: float = Field(0.62, ge=0, le=1)
    correlation_dedup_threshold: float = Field(0.80, ge=0, le=1)
    stablecoin_depeg_threshold_pct: float = Field(0.5, gt=0, le=100)
    macro_blackout_before_hours: float = Field(2.0, ge=0, le=168)
    macro_blackout_after_hours: float = Field(1.0, ge=0, le=168)
    data_freshness_max_age_seconds: int = Field(5400, gt=0)
    stablecoin_poll_minutes: int = Field(10, ge=1, le=1440)
    news_poll_minutes: int = Field(15, ge=1, le=1440)
    full_scan_minutes: int = Field(60, ge=1, le=1440)
    remote_macro_calendar_url: str = ""
    custom_macro_events: list[MacroEvent] = Field(default_factory=list)
    notifications: Notifications = Field(default_factory=Notifications)

    @model_validator(mode="after")
    def news_policy(self):
        if not self.news_blackout_enabled:
            self.news_emergency_exit = False
        return self

    @field_validator("remote_macro_calendar_url")
    @classmethod
    def validate_calendar_url(cls, value: str) -> str:
        return _validate_external_https_url(value)

    def public_view(self) -> dict:
        data = self.model_dump(mode="json")
        notifications = data["notifications"]
        for channel, field in SECRET_FIELDS.items():
            secret = notifications[field]
            notifications[f"has_{channel}"] = bool(secret)
            notifications[field] = ("***" + (secret[-4:] if len(secret) > 4 else "")) if secret else ""
        return data


PRESET_FIELDS = {
    "conservative": dict(universe_size=30, max_candidates=1, min_confidence_threshold=0.72,
                         correlation_dedup_threshold=0.70, stablecoin_depeg_threshold_pct=0.4,
                         macro_blackout_before_hours=3, macro_blackout_after_hours=2),
    "balanced": {},
    "active": dict(universe_size=50, max_candidates=10, min_confidence_threshold=0.57,
                   correlation_dedup_threshold=0.85, stablecoin_depeg_threshold_pct=0.6,
                   macro_blackout_before_hours=1, macro_blackout_after_hours=0.5),
}
PRESET_KEYS = PRESET_FIELDS["conservative"].keys()


def apply_preset(config: IntelConfig, preset: Preset) -> IntelConfig:
    defaults = IntelConfig().model_dump(include=set(PRESET_KEYS))
    return config.model_copy(update={**defaults, **PRESET_FIELDS[preset], "preset": preset})


def patch_config(config: IntelConfig, patch: dict) -> IntelConfig:
    data = config.model_dump()
    patch = patch.copy()
    preset = patch.get("preset")
    if isinstance(preset, str) and preset in PRESET_FIELDS:
        data = apply_preset(config, preset).model_dump()
    if "notifications" in patch:
        updates = patch.pop("notifications")
        if not isinstance(updates, dict):
            return IntelConfig.model_validate({**data, "notifications": updates})
        updates = updates.copy()
    else:
        updates = {}
    for channel, field in SECRET_FIELDS.items():
        clear = updates.pop(f"clear_{channel}", False) is True
        clear = (patch.pop(f"clear_{channel}", False) is True) or clear
        if clear:
            updates[field] = ""
        elif isinstance(updates.get(field), str) and updates[field].startswith("***"):
            del updates[field]
    data["notifications"].update(updates)
    if any(key in patch and patch[key] != data[key] for key in PRESET_KEYS) and preset in (
        None, "conservative", "balanced", "active"
    ):
        patch["preset"] = "custom"
    return IntelConfig.model_validate({**data, **patch})


class IntelStore:
    def __init__(
        self, directory: str | Path | None = None, *,
        commit: Callable[[], None] | None = None, reload: Callable[[], None] | None = None,
    ):
        self.directory = Path(directory or os.getenv("INTEL_DATA_DIR", ".intel_data")).resolve()
        self.commit = commit
        self.reload = reload
        self._io_lock = RLock()

    def read(self, name: str, default=None):
        with self._io_lock:
            if self.reload:
                self.reload()
            try:
                return json.loads((self.directory / f"{name}.json").read_text(encoding="utf-8"))
            except FileNotFoundError:
                return default

    def write(self, name: str, data) -> None:
        with self._io_lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory, delete=False) as handle:
                    temporary = Path(handle.name)
                    json.dump(data, handle, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                os.replace(temporary, self.directory / f"{name}.json")
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            if self.commit:
                self.commit()

    def config(self) -> IntelConfig:
        return IntelConfig.model_validate(self.read("config", {}))


def utc_iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat().replace("+00:00", "Z")
