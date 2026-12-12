import os
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend.okx.models import Money


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_access_token: SecretStr | None = None
    app_dev_ephemeral_token: bool = False
    app_session_secret: SecretStr | None = None
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8000, ge=1, le=65535)
    app_cookie_secure: bool = False
    app_session_ttl_seconds: int = Field(default=43200, gt=0)
    app_login_max_attempts: int = Field(default=5, gt=0)
    app_login_window_seconds: int = Field(default=60, gt=0)
    app_cors_origins: list[str] = Field(default_factory=list)
    app_data_dir: str = ""

    okx_simulated: bool = True
    okx_execution_mode: Literal["paper", "shadow", "okx"] = "paper"
    okx_allow_live: bool = False
    okx_live_ui_locked: bool = False
    okx_api_key: SecretStr | None = None
    okx_api_secret: SecretStr | None = None
    okx_passphrase: SecretStr | None = None
    risk_max_order_notional_usdt: Money = 2500
    risk_max_total_exposure_usdt: Money = 10000
    risk_max_daily_loss_usdt: Money = 500
    ai_context_url: str = ""
    ai_risk_gate_enabled: bool = False
    ai_risk_gate_timeout_seconds: float = Field(3.0, gt=0, allow_inf_nan=False)

    def resolved_data_dir(self) -> Path:
        if self.app_data_dir.strip():
            return Path(self.app_data_dir)
        return Path(os.getenv("INTEL_DATA_DIR", ".intel_data"))

    @property
    def okx_credentials_configured(self) -> bool:
        return all(value and value.get_secret_value() for value in (
            self.okx_api_key, self.okx_api_secret, self.okx_passphrase,
        ))
