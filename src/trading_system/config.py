from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from trading_system.domain.observability import (
    ProductionSettingsInput,
    validate_credential_separation,
    validate_production_settings,
)


def _secret_or_none(value: SecretStr | None) -> str | None:
    if value is None:
        return None
    text = value.get_secret_value().strip()
    return text or None


class Settings(BaseSettings):
    """Validated application configuration sourced from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    environment: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    database_url: str = "postgresql+asyncpg://trading:trading@localhost:5432/trading"
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"
    temporal_task_queue: str = "trading-jobs"
    temporal_tls: bool = False
    temporal_api_key: SecretStr | None = None
    s3_endpoint_url: str | None = "http://localhost:9000"
    s3_region: str = "us-east-1"
    s3_bucket: str = "trading-system"
    s3_access_key: SecretStr = SecretStr("minioadmin")
    s3_secret_key: SecretStr = SecretStr("minioadmin")
    jwt_secret: SecretStr = SecretStr("development-only-secret-change-me-now")
    jwt_access_minutes: int = Field(default=15, ge=1, le=60)
    jwt_refresh_days: int = Field(default=30, ge=1, le=90)
    bootstrap_token: SecretStr = SecretStr("development-bootstrap-token")
    cors_allowed_origins: list[str] = []
    alpaca_api_key: SecretStr | None = None
    alpaca_secret_key: SecretStr | None = None
    trading_mode: Literal["disabled", "paper"] = "disabled"
    alpaca_paper_api_key: SecretStr | None = None
    alpaca_paper_secret_key: SecretStr | None = None
    alpaca_live_api_key: SecretStr | None = None
    alpaca_live_secret_key: SecretStr | None = None
    paper_daily_schedule_hour: int = Field(default=9, ge=0, le=23)
    paper_daily_schedule_minute: int = Field(default=35, ge=0, le=59)
    sentry_dsn: str | None = None
    alert_webhook_url: SecretStr | None = None

    @field_validator(
        "alpaca_paper_api_key",
        "alpaca_paper_secret_key",
        "alpaca_api_key",
        "alpaca_secret_key",
        "alpaca_live_api_key",
        "alpaca_live_secret_key",
        "temporal_api_key",
        "alert_webhook_url",
        mode="before",
    )
    @classmethod
    def blank_secret_is_none(cls, value: object) -> object:
        if value is None or value == "":
            return None
        if isinstance(value, SecretStr) and not value.get_secret_value().strip():
            return None
        return value

    @field_validator("jwt_secret")
    @classmethod
    def validate_jwt_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET must contain at least 32 characters")
        return value

    @model_validator(mode="after")
    def validate_runtime_settings(self) -> Settings:
        if self.trading_mode == "paper" and (
            self.alpaca_paper_api_key is None or self.alpaca_paper_secret_key is None
        ):
            raise ValueError(
                "ALPACA_PAPER_API_KEY and ALPACA_PAPER_SECRET_KEY are required "
                "when TRADING_MODE=paper"
            )
        validate_credential_separation(
            trading_mode=self.trading_mode,
            paper_api_key=_secret_or_none(self.alpaca_paper_api_key),
            paper_secret_key=_secret_or_none(self.alpaca_paper_secret_key),
            market_data_api_key=_secret_or_none(self.alpaca_api_key),
            market_data_secret_key=_secret_or_none(self.alpaca_secret_key),
            live_api_key=_secret_or_none(self.alpaca_live_api_key),
            live_secret_key=_secret_or_none(self.alpaca_live_secret_key),
        )
        if self.environment == "production":
            validate_production_settings(
                ProductionSettingsInput(
                    jwt_secret=self.jwt_secret.get_secret_value(),
                    bootstrap_token=self.bootstrap_token.get_secret_value(),
                    s3_access_key=self.s3_access_key.get_secret_value(),
                    s3_secret_key=self.s3_secret_key.get_secret_value(),
                    s3_endpoint_url=self.s3_endpoint_url,
                    temporal_address=self.temporal_address,
                    temporal_tls=self.temporal_tls,
                    trading_mode=self.trading_mode,
                    paper_api_key=_secret_or_none(self.alpaca_paper_api_key),
                    paper_secret_key=_secret_or_none(self.alpaca_paper_secret_key),
                    market_data_api_key=_secret_or_none(self.alpaca_api_key),
                    market_data_secret_key=_secret_or_none(self.alpaca_secret_key),
                    live_api_key=_secret_or_none(self.alpaca_live_api_key),
                    live_secret_key=_secret_or_none(self.alpaca_live_secret_key),
                )
            )
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    def secret_values(self) -> tuple[str, ...]:
        candidates = (
            self.jwt_secret.get_secret_value(),
            self.bootstrap_token.get_secret_value(),
            self.s3_access_key.get_secret_value(),
            self.s3_secret_key.get_secret_value(),
            _secret_or_none(self.temporal_api_key),
            _secret_or_none(self.alpaca_api_key),
            _secret_or_none(self.alpaca_secret_key),
            _secret_or_none(self.alpaca_paper_api_key),
            _secret_or_none(self.alpaca_paper_secret_key),
            _secret_or_none(self.alert_webhook_url),
            self.sentry_dsn,
        )
        return tuple(value for value in candidates if value)


@lru_cache
def get_settings() -> Settings:
    return Settings()
