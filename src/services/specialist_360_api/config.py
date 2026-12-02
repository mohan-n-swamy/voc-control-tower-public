"""
specialist-360-api service configuration — mirrors voc_orchestrator/config.py pattern.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Specialist360Config(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore",
    )

    # Port (override via SPECIALIST_360_PORT env var)
    specialist_360_port: int = Field(default=8006, validation_alias="SPECIALIST_360_PORT")

    # Shared internal API key
    voc_ct_internal_api_key: str = Field(default="", validation_alias="VOC_CT_INTERNAL_API_KEY")

    # Auth-gate verify URL — used by PATH B (Bearer token → cookie proxy).
    # Default targets auth-gate container on the Docker internal network.
    # Set to empty string to disable Bearer verification (nginx-only mode).
    auth_gate_verify_url: str = Field(
        default="http://voc-ct-auth-gate:8005/auth/check",
        validation_alias="AUTH_GATE_VERIFY_URL",
    )

    # V2-GOV (spec 217 C9 / risks R9): comma-separated emails allowed to POST
    # /v1/governance/rebuild-request. Deny-default until a data-quality-owner
    # tier exists. A person, never a shared inbox.
    voc_ct_dq_owners: str = Field(default="", validation_alias="VOC_CT_DQ_OWNERS")

    # Postgres — DATABASE_URL preferred; PG_* fallback
    database_url: str = Field(default="", validation_alias="DATABASE_URL")
    pg_host: str = Field(default="localhost", validation_alias="PG_HOST")
    pg_port: int = Field(default=5432, validation_alias="PG_PORT")
    pg_db: str = Field(default="voc_control_tower", validation_alias="PG_DB")
    pg_user: str = Field(default="voc_specialist_360", validation_alias="PG_USER")
    pg_password: str = Field(default="", validation_alias="PG_PASSWORD")

    @property
    def pg_dsn(self) -> str:
        if self.database_url:
            return self.database_url
        return f"postgresql://{self.pg_user}:{self.pg_password}" f"@{self.pg_host}:{self.pg_port}/{self.pg_db}"


settings = Specialist360Config()  # type: ignore[call-arg]
