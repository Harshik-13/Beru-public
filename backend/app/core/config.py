from enum import StrEnum

from pydantic_settings import BaseSettings, SettingsConfigDict


class AppEnvironment(StrEnum):
    DEVELOPMENT = "development"
    STAGING = "staging"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # Application
    app_name: str = "beru"
    app_version: str = "0.1.0"
    app_env: AppEnvironment = AppEnvironment.DEVELOPMENT
    secret_key: str = "CHANGE-ME-IN-PRODUCTION"  # noqa: S105
    log_level: str = "INFO"
    app_public_origin: str = ""
    web_concurrency_expected: int = 1
    db_echo: bool = False

    # Database
    database_url: str = "postgresql+asyncpg://beru:changeme@localhost:5432/beru"

    # Web Auth (Google OIDC)
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = ""
    google_allowed_hd: str = ""
    google_pilot_allowed_email: str = ""
    session_ttl_hours: int = 168

    # LLM Provider
    assistant_enabled: bool = True
    llm_provider: str = "mock"
    llm_model: str = "mock"
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_fallback_enabled: bool = False
    llm_fallback_provider: str = ""
    llm_fallback_model: str = ""
    llm_fallback_api_key: str = ""
    llm_fallback_base_url: str = ""
    llm_timeout_seconds: int = 60
    llm_max_retries: int = 2
    llm_retry_base_delay: float = 1.0

    # LLM Rate Limiting (per student)
    llm_rate_limit_max_requests: int = 30
    llm_rate_limit_window_seconds: int = 60

    # Portal Integration
    portal_sync_enabled: bool = False
    portal_base_url: str = "https://portal.example.edu"
    portal_credential_encryption_key: str = ""
    portal_identity_hmac_key: str = ""
    attendance_stale_after_hours: int = 24

    # Telegram Bot (disabled by default in V1 web MVP)
    telegram_enabled: bool = False
    telegram_bot_token: str = ""  # Required if telegram_enabled=True, no default
    telegram_poll_timeout_seconds: int = 30
    telegram_drop_pending_updates: bool = True

    # Briefing Scheduler
    briefing_scheduler_interval_seconds: int = 60
    briefing_default_time: str = "08:30"
    briefing_default_timezone: str = "Asia/Kolkata"

    def validate_security_config(self) -> None:
        """Fail fast at startup on unsafe security configuration."""
        if self.web_concurrency_expected > 1:
            raise ValueError(
                "V1 MVP supports only a single worker (WEB_CONCURRENCY_EXPECTED=1)."
            )

        if self.portal_base_url and not self.portal_base_url.lower().startswith("https://"):
            if self.app_env == AppEnvironment.PRODUCTION or self.portal_sync_enabled:
                raise ValueError("PORTAL_BASE_URL must use https://")

        if self.portal_sync_enabled:
            if not self.portal_credential_encryption_key:
                raise ValueError(
                    "PORTAL_CREDENTIAL_ENCRYPTION_KEY is required when PORTAL_SYNC_ENABLED=true"
                )
            from cryptography.fernet import Fernet

            try:
                Fernet(self.portal_credential_encryption_key.encode())
            except Exception as exc:
                raise ValueError("PORTAL_CREDENTIAL_ENCRYPTION_KEY is not a valid Fernet key") from exc
            if not self.portal_identity_hmac_key or len(self.portal_identity_hmac_key) < 32:
                raise ValueError(
                    "PORTAL_IDENTITY_HMAC_KEY (min 32 chars) is required when PORTAL_SYNC_ENABLED=true"
                )

        if self.app_env == AppEnvironment.PRODUCTION:
            if self.secret_key in ("", "CHANGE-ME-IN-PRODUCTION") or len(self.secret_key) < 32:
                raise ValueError("SECRET_KEY must be set to at least 32 chars in production")
            if self.app_public_origin and not self.app_public_origin.lower().startswith("https://"):
                raise ValueError("APP_PUBLIC_ORIGIN must use https:// in production")
            if self.google_redirect_uri and not self.google_redirect_uri.lower().startswith("https://"):
                raise ValueError("GOOGLE_REDIRECT_URI must use https:// in production")


settings = Settings()
