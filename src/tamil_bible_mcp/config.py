"""Configuration management via environment variables."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for the Tamil Bible MCP server."""

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    tamil_bible_db_path: Path = Field(
        default=Path("data/tamil_bible.db"),
        description="Path to the read-only SQLite FTS5 database.",
    )
    source_sql_path: Path = Field(
        default=Path("data/t_mybibleview.sql"),
        description="Path to original read-only SQL backup (ETL only).",
    )
    mcp_transport: Literal["stdio", "streamable-http"] = Field(
        default="stdio",
        description="MCP transport protocol.",
    )
    mcp_host: str = Field(default="127.0.0.1", description="Bind host for HTTP transport.")
    mcp_port: int = Field(default=8000, ge=1, le=65535, description="Bind port for HTTP transport.")
    mcp_http_path: str = Field(default="/mcp", description="Streamable HTTP endpoint path.")
    mcp_stateless_http: bool = Field(
        default=True,
        description="Use stateless Streamable HTTP mode for scalable multi-client access.",
    )
    mcp_api_key: str = Field(
        default="",
        description="Optional Bearer API key required for HTTP transport when non-empty.",
    )
    mcp_allowed_hosts: str = Field(
        default="127.0.0.1,localhost",
        description="Comma-separated allowed Host header hostnames for HTTP transport.",
    )
    mcp_cors_origins: str = Field(
        default="",
        description="Comma-separated allowed CORS origins for HTTP transport.",
    )
    mcp_rate_limit_requests: int = Field(
        default=120,
        ge=1,
        le=100_000,
        description="Max HTTP requests per client per sliding window.",
    )
    mcp_rate_limit_window_seconds: int = Field(
        default=60,
        ge=1,
        le=3600,
        description="Rate-limit sliding window duration in seconds.",
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO",
        description="Logging level (logs always go to stderr in stdio mode).",
    )

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @property
    def allowed_hosts_list(self) -> list[str]:
        return [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.mcp_cors_origins.split(",") if o.strip()]

    def resolve_db_path(self) -> Path:
        path = self.tamil_bible_db_path.expanduser()
        if path.is_absolute():
            return path
        if path.exists():
            return path.resolve()
        # Fallback relative to repository root (src/tamil_bible_mcp/config.py -> repo root)
        repo_relative = Path(__file__).resolve().parents[2] / path
        if repo_relative.exists():
            return repo_relative.resolve()
        return path.resolve()


def get_settings() -> Settings:
    """Return a fresh Settings instance from environment / .env."""
    return Settings()
