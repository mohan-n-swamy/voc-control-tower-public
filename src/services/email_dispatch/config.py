"""
email-dispatch service configuration — per LLD §3 + Conventions.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class EmailDispatchConfig(BaseSettings):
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
    pg_user: str = Field(default="voc_email_dispatch", validation_alias="PG_USER")
    pg_password: str = Field(default="", validation_alias="PG_PASSWORD")

    # Deployment stage (1 = shadow-review; 2/3/4 unlocked later)
    stage: int = Field(default=1, validation_alias="STAGE")

    # Path to email routing YAML (rules_engine reads this)
    email_routing_yaml: str = Field(
        default="/opt/voc-control-tower/rules/email_routing.yaml",
        validation_alias="EMAIL_ROUTING_YAML",
    )

    # gws keyring path for work account (per skill-routing.md)
    gws_work_home: str = Field(default="~/.gws/work", validation_alias="GWS_WORK_HOME")

    @property
    def pg_dsn(self) -> str:
        # Phase 1.3 (2026-05-09): prefer DATABASE_URL when set; fall back to PG_*.
        if self.database_url:
            return self.database_url
        return f"postgresql+psycopg://{self.pg_user}:{self.pg_password}" f"@{self.pg_host}:{self.pg_port}/{self.pg_db}"


settings = EmailDispatchConfig()  # type: ignore[call-arg]
