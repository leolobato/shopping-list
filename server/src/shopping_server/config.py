from pathlib import Path
from typing import Annotated, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    public_base_url: str = "http://localhost:8080"
    data_dir: Path = Path("/data")

    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None

    admin_emails: Annotated[list[str], NoDecode] = []
    signup_mode: Literal["invite", "open"] = "invite"
    anthropic_api_key: str | None = None
    apple_team_id: str = ""
    app_bundle_id: str = ""
    git_commit: str = "unknown"
    allowed_hosts: Annotated[list[str], NoDecode] = []
    # Extra browser origins accepted on /mcp (the public origin, localhost and the Claude/ChatGPT web apps always are).
    allowed_origins: Annotated[list[str], NoDecode] = []
    dev_email_log: bool = False
    # Keep raw recipe payloads under {DATA_DIR}/imports for debugging (off by default: they hold user data).
    import_archive: bool = False

    # SSE heartbeat interval in seconds (configurable for tests).
    sse_ping_seconds: float = 20

    # Abuse limits (in-process; single uvicorn worker). Defaults suit a household-sized deployment.
    emails_per_hour: int = 60
    emails_per_day: int = 300
    registrations_per_ip_per_hour: int = 10
    authorize_per_ip_per_hour: int = 60
    max_oauth_clients: int = 1000
    llm_calls_per_household_per_day: int = 50
    max_items_per_household: int = 5000
    max_sse_per_user: int = 10
    # How often the background task purges expired rows, idle OAuth clients and old import folders.
    maintenance_interval_seconds: float = 3600

    @field_validator("admin_emails", "allowed_hosts", "allowed_origins", mode="before")
    @classmethod
    def _csv(cls, value: object) -> object:
        return _split_csv(value)

    @property
    def is_https(self) -> bool:
        return self.public_base_url.lower().startswith("https://")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "shopping.db"

    @property
    def base_url(self) -> str:
        return self.public_base_url.rstrip("/")

    @property
    def mcp_url(self) -> str:
        """The MCP endpoint, which is also the OAuth resource identifier (RFC 8707 / RFC 9728)."""
        return f"{self.base_url}/mcp"
