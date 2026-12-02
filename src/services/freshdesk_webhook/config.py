"""
freshdesk-webhook service configuration — per LLD §1 + Conventions.
All values from environment variables via pydantic-settings BaseSettings.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class FreshdeskConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore",  # ignore env vars from shared .env not owned by this service
    )

    # Freshdesk webhook HMAC-SHA256 signing secret
    freshdesk_webhook_secret: str = Field(..., validation_alias="FRESHDESK_WEBHOOK_SECRET")

    # Postgres connection — DATABASE_URL preferred (Phase 1.0+ canonical),
    # PG_* fallback for legacy/dev environments without a full DSN.
    database_url: str = Field(default="", validation_alias="DATABASE_URL")
    pg_host: str = Field(default="localhost", validation_alias="PG_HOST")
    pg_port: int = Field(default=5432, validation_alias="PG_PORT")
    pg_db: str = Field(default="voc_control_tower", validation_alias="PG_DB")
    pg_user: str = Field(default="voc_freshdesk_webhook", validation_alias="PG_USER")
    pg_password: str = Field(default="", validation_alias="PG_PASSWORD")

    # Shared internal API key (used by inter-service callers hitting GET /v1/webhooks/{id})
    voc_ct_internal_api_key: str = Field(default="", validation_alias="VOC_CT_INTERNAL_API_KEY")

    # Replay-attack window: signatures older than this many seconds are rejected
    signature_window_seconds: int = Field(default=300, validation_alias="SIGNATURE_WINDOW_SECONDS")

    @property
    def pg_dsn(self) -> str:
        # Phase 1.3 (2026-05-09): prefer DATABASE_URL when set; fall back to PG_*.
        # Drops the per-service PG_HOST/USER/PASSWORD compose-override that was
        # added in commit e30cafd as the original Phase 1.0 unblocker.
        if self.database_url:
            return self.database_url
        return f"postgresql+psycopg://{self.pg_user}:{self.pg_password}" f"@{self.pg_host}:{self.pg_port}/{self.pg_db}"


settings = FreshdeskConfig()  # type: ignore[call-arg]  # loaded from env at import time
