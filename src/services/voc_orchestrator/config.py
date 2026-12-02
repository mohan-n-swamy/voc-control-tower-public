"""
voc-orchestrator service configuration — per LLD §2 + Conventions.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OrchestratorConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore",  # ignore env vars from shared .env not owned by this service
    )

    # Shared internal API key
    voc_ct_internal_api_key: str = Field(default="", validation_alias="VOC_CT_INTERNAL_API_KEY")

    # Postgres — DATABASE_URL preferred (Phase 1.3+); PG_* fallback.
    database_url: str = Field(default="", validation_alias="DATABASE_URL")
    pg_host: str = Field(default="localhost", validation_alias="PG_HOST")
    pg_port: int = Field(default=5432, validation_alias="PG_PORT")
    pg_db: str = Field(default="voc_control_tower", validation_alias="PG_DB")
    pg_user: str = Field(default="voc_orchestrator", validation_alias="PG_USER")
    pg_password: str = Field(default="", validation_alias="PG_PASSWORD")

    # Subprocess timeout for cron workers (seconds)
    worker_timeout_seconds: int = Field(default=300, validation_alias="WORKER_TIMEOUT_SECONDS")

    # Pipeline defaults
    nps_callback_default_days: int = Field(default=7, validation_alias="NPS_CALLBACK_DEFAULT_DAYS")

    # Worker retry config (Thing 2)
    worker_max_retries: int = Field(default=3, validation_alias="WORKER_MAX_RETRIES")

    @property
    def pg_dsn(self) -> str:
        # Phase 1.3 (2026-05-09): prefer DATABASE_URL when set; fall back to PG_*.
        if self.database_url:
            return self.database_url
        return f"postgresql+psycopg://{self.pg_user}:{self.pg_password}" f"@{self.pg_host}:{self.pg_port}/{self.pg_db}"


settings = OrchestratorConfig()  # type: ignore[call-arg]
