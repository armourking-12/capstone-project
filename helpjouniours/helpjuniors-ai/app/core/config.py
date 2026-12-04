"""Application configuration loaded from environment variables."""

from __future__ import annotations

import ssl
from functools import lru_cache
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_SUPPORTED_ASYNC_SCHEMES = {
    "postgres",
    "postgresql",
    "postgresql+psycopg",
    "postgresql+asyncpg",
    "sqlite",
    "sqlite+aiosqlite",
}


def validate_database_url_format(raw_url: str, field_name: str = "GRAPH_DATABASE_URL") -> str:
    """Validate database URL scheme and host without exposing credentials in errors."""
    url = raw_url.strip()
    if not url:
        return url

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in _SUPPORTED_ASYNC_SCHEMES:
        raise ValueError(
            f"{field_name} has unsupported scheme '{parsed.scheme or 'missing'}'. "
            "Expected a PostgreSQL URL (postgresql://...) or SQLite URL (sqlite://...)."
        )

    if scheme not in ("sqlite", "sqlite+aiosqlite") and not parsed.hostname:
        raise ValueError(
            f"{field_name} is missing a database hostname. "
            "Expected format: postgresql://user:password@host/dbname?sslmode=require"
        )
    return url


def validate_http_url_format(
    raw_url: str,
    field_name: str,
    *,
    require_https: bool = False,
) -> str:
    """Validate an HTTP(S) URL cleanly without echoing sensitive query data."""
    url = raw_url.strip().rstrip("/")
    if not url:
        return ""
    parsed = urlparse(url)
    allowed_schemes = {"https"} if require_https else {"https", "http"}
    if parsed.scheme.lower() not in allowed_schemes or not parsed.hostname:
        expected = "https://..." if require_https else "https://... (or http://... in non-prod)"
        raise ValueError(f"{field_name} must be a valid URL ({expected}).")
    return url


def normalize_async_database_url(
    raw_url: str,
    connect_timeout_seconds: int = 15,
) -> tuple[str, dict[str, Any]]:
    """Convert a PostgreSQL or SQLite URL into an async SQLAlchemy URL + connect_args."""
    url = validate_database_url_format(raw_url)
    if url.startswith("sqlite+aiosqlite://"):
        return url, {}
    if url.startswith("sqlite://"):
        return url.replace("sqlite://", "sqlite+aiosqlite://", 1), {}

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme in ("postgres", "postgresql", "postgresql+psycopg"):
        scheme = "postgresql+asyncpg"

    query_items = dict(parse_qsl(parsed.query, keep_blank_values=True))
    sslmode = query_items.pop("sslmode", "").lower()
    query_items.pop("channel_binding", None)

    connect_args: dict[str, Any] = {"timeout": connect_timeout_seconds}
    if sslmode in ("require", "verify-ca", "verify-full"):
        if sslmode == "verify-full":
            connect_args["ssl"] = ssl.create_default_context()
        else:
            connect_args["ssl"] = "require"
    elif sslmode == "disable":
        connect_args["ssl"] = False

    clean_query = urlencode(query_items)
    normalized = urlunparse(parsed._replace(scheme=scheme, query=clean_query))
    return normalized, connect_args


def normalize_sync_database_url(raw_url: str) -> str:
    """Convert a PostgreSQL or SQLite URL into a sync SQLAlchemy/Alembic URL."""
    url = validate_database_url_format(raw_url)
    if url.startswith("sqlite+aiosqlite://"):
        return url.replace("sqlite+aiosqlite://", "sqlite://", 1)
    if url.startswith("sqlite://"):
        return url

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme in ("postgres", "postgresql", "postgresql+asyncpg"):
        scheme = "postgresql+psycopg"

    return urlunparse(parsed._replace(scheme=scheme))


class Settings(BaseSettings):
    """Typed application settings backed strictly by helpjuniors-ai/.env and process env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    # Application
    app_name: str = Field(default="HelpJuniors GraphRAG API")
    app_version: str = Field(default="0.1.0")
    environment: str = Field(default="development")
    debug: bool = Field(default=False)
    log_level: str = Field(default="INFO")
    log_format: str = Field(default="json")

    # Server & CORS
    host: str = Field(default="127.0.0.1")
    port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: str = Field(default="http://localhost:3000,https://helpjuniours.store")

    # Dedicated GraphRAG Database (strictly isolated from Next.js website's DATABASE_URL)
    graph_database_url: str | None = Field(default=None)
    graph_database_direct_url: str | None = Field(default=None)
    db_pool_size: int = Field(default=3, ge=1, le=20)
    db_max_overflow: int = Field(default=2, ge=0, le=20)
    db_pool_recycle_seconds: int = Field(default=300, ge=30)
    db_connect_timeout_seconds: int = Field(default=15, ge=2, le=60)

    # Clerk Session JWT Verification (Milestone 2)
    clerk_auth_enabled: bool = Field(default=True)
    clerk_issuer_url: str = Field(
        default="",
        validation_alias=AliasChoices("CLERK_ISSUER_URL", "CLERK_ISSUER"),
    )
    clerk_jwks_url: str = Field(default="")
    clerk_auth_audience: str = Field(default="")
    clerk_authorized_parties: str = Field(default="")
    clerk_allowed_algorithms: str = Field(default="RS256")
    clerk_jwks_cache_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    clerk_jwks_timeout_seconds: float = Field(default=5.0, ge=1.0, le=30.0)
    clerk_jwt_leeway_seconds: int = Field(default=10, ge=0, le=120)

    # Internal service-to-service secret (for Next.js server-verified moderation/consent handoff)
    internal_api_secret: str = Field(default="")
    allow_dev_extraction_input: bool = Field(default=True)

    # Gemini Document Understanding (Milestone 3)
    gemini_enabled: bool = Field(default=True)
    gemini_api_key: str = Field(default="")
    gemini_model: str = Field(default="gemini-2.5-flash")
    gemini_extraction_prompt_version: str = Field(default="v1.0")
    gemini_extraction_schema_version: str = Field(default="v1.0")
    gemini_max_output_tokens: int = Field(default=8192, ge=256, le=65536)
    gemini_request_timeout: float = Field(default=60.0, ge=5.0, le=300.0)
    gemini_max_retries: int = Field(default=3, ge=0, le=6)
    gemini_retry_base_seconds: float = Field(default=1.0, ge=0.1, le=30.0)
    gemini_retry_max_seconds: float = Field(default=30.0, ge=1.0, le=120.0)
    gemini_inline_max_bytes: int = Field(default=15 * 1024 * 1024, ge=1024)

    # Free-tier cost & ingestion safety limits (conservative defaults)
    gemini_daily_request_limit: int = Field(
        default=200,
        ge=1,
        validation_alias=AliasChoices("GEMINI_MAX_DAILY_REQUESTS", "GEMINI_DAILY_REQUEST_LIMIT"),
    )
    gemini_monthly_request_limit: int = Field(default=4000, ge=1)
    gemini_daily_token_limit: int = Field(default=500_000, ge=1000)
    gemini_max_daily_input_tokens: int = Field(default=400_000, ge=1000)
    gemini_max_daily_output_tokens: int = Field(default=100_000, ge=500)
    max_pages_per_document: int = Field(default=50, ge=1, le=1000)
    max_file_size_mb: int = Field(
        default=25,
        ge=1,
        le=100,
        validation_alias=AliasChoices("GEMINI_MAX_FILE_SIZE_MB", "MAX_FILE_SIZE_MB"),
    )
    extraction_cache_ttl_days: int = Field(default=90, ge=1, le=3650)

    # Document Intelligence & Grounded Study Chat (Milestone 4)
    gemini_intelligence_prompt_version: str = Field(default="m4-v1.0")
    gemini_intelligence_schema_version: str = Field(default="m4-v1.0")
    gemini_intelligence_max_output_tokens: int = Field(default=8192, ge=256, le=65536)
    intelligence_cache_ttl_days: int = Field(default=90, ge=1, le=3650)
    gemini_chat_prompt_version: str = Field(default="chat-v1.0")
    gemini_chat_max_output_tokens: int = Field(default=2048, ge=128, le=16384)
    chat_cache_ttl_days: int = Field(default=14, ge=1, le=365)

    # Optional explicit pricing (only used when operator sets non-null rates; never guessed)
    gemini_input_cost_per_1m_usd: float | None = Field(default=None, ge=0.0)
    gemini_output_cost_per_1m_usd: float | None = Field(default=None, ge=0.0)

    @field_validator("graph_database_url")
    @classmethod
    def validate_graph_database_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return validate_database_url_format(value, field_name="GRAPH_DATABASE_URL")

    @field_validator("graph_database_direct_url")
    @classmethod
    def validate_graph_database_direct_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return validate_database_url_format(value, field_name="GRAPH_DATABASE_DIRECT_URL")

    @field_validator("clerk_issuer_url")
    @classmethod
    def validate_clerk_issuer_url(cls, value: str) -> str:
        return validate_http_url_format(value, "CLERK_ISSUER_URL")

    @field_validator("clerk_jwks_url")
    @classmethod
    def validate_clerk_jwks_url(cls, value: str) -> str:
        return validate_http_url_format(value, "CLERK_JWKS_URL")

    @field_validator("clerk_allowed_algorithms")
    @classmethod
    def validate_allowed_algorithms(cls, value: str) -> str:
        algs = [item.strip().upper() for item in value.split(",") if item.strip()]
        if not algs:
            raise ValueError("CLERK_ALLOWED_ALGORITHMS must specify at least one algorithm (e.g. RS256).")
        disallowed = {"NONE", "HS256", "HS384", "HS512"}
        for alg in algs:
            if alg in disallowed:
                raise ValueError(
                    f"Algorithm '{alg}' is not permitted for JWKS asymmetric verification."
                )
        return ",".join(algs)

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        upper = value.upper().strip()
        if upper not in allowed:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(allowed)}")
        return upper

    @field_validator("log_format")
    @classmethod
    def validate_log_format(cls, value: str) -> str:
        lower = value.lower().strip()
        if lower not in {"json", "text"}:
            raise ValueError("LOG_FORMAT must be 'json' or 'text'")
        return lower

    @model_validator(mode="after")
    def validate_production_auth_settings(self) -> "Settings":
        if self.is_production:
            if not self.clerk_auth_enabled:
                raise ValueError("CLERK_AUTH_ENABLED cannot be false in production.")
            if not self.clerk_issuer_url or not self.clerk_jwks_url:
                raise ValueError(
                    "CLERK_ISSUER_URL and CLERK_JWKS_URL are required in production."
                )
            if not self.clerk_issuer_url.startswith("https://") or not self.clerk_jwks_url.startswith("https://"):
                raise ValueError(
                    "CLERK_ISSUER_URL and CLERK_JWKS_URL must use https:// in production."
                )
        return self

    @property
    def effective_database_url(self) -> str | None:
        """Return configured GraphRAG database URL (GRAPH_DATABASE_URL only)."""
        if self.graph_database_url and self.graph_database_url.strip():
            return self.graph_database_url.strip()
        return None

    @property
    def effective_direct_database_url(self) -> str | None:
        """Return direct (non-pooler) GraphRAG URL for Alembic migrations when available."""
        for candidate in (self.graph_database_direct_url, self.graph_database_url):
            if candidate and candidate.strip():
                return candidate.strip()
        return None

    @property
    def clerk_allowed_algorithm_list(self) -> list[str]:
        return [a.strip() for a in self.clerk_allowed_algorithms.split(",") if a.strip()]

    @property
    def clerk_authorized_party_list(self) -> list[str]:
        return [p.strip().rstrip("/") for p in self.clerk_authorized_parties.split(",") if p.strip()]

    @property
    def is_clerk_configured(self) -> bool:
        return bool(self.clerk_issuer_url and self.clerk_jwks_url)

    @property
    def is_gemini_ready(self) -> bool:
        return bool(self.gemini_enabled and self.gemini_api_key.strip() and self.gemini_model.strip())

    @property
    def cors_origin_list(self) -> list[str]:
        """Parse comma-separated CORS origins cleanly."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance (clear cache in tests if env changes)."""
    return Settings()
