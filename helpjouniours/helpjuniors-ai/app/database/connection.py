"""Async SQLAlchemy 2 connection pool and health verification."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings, get_settings, normalize_async_database_url
from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class DatabaseHealthResult:
    """Result of a database readiness check."""

    configured: bool
    connected: bool
    latency_ms: float | None = None
    dialect: str | None = None
    error: str | None = None


class DatabaseManager:
    """Manages lifecycle of the async SQLAlchemy engine and session factory."""

    def __init__(self) -> None:
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None
        self._dialect: str | None = None

    @property
    def is_configured(self) -> bool:
        return self._engine is not None and self._session_factory is not None

    @property
    def engine(self) -> AsyncEngine | None:
        return self._engine

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession] | None:
        return self._session_factory

    def configure(self, settings: Settings) -> None:
        """Initialize the async engine when a database URL is configured."""
        raw_url = settings.effective_database_url
        if not raw_url:
            logger.warning(
                "GRAPH_DATABASE_URL is not configured; running without GraphRAG DB pool."
            )
            self._engine = None
            self._session_factory = None
            self._dialect = None
            return

        async_url, connect_args = normalize_async_database_url(
            raw_url,
            connect_timeout_seconds=settings.db_connect_timeout_seconds,
        )
        is_sqlite = async_url.startswith("sqlite")

        engine_kwargs: dict[str, object] = {
            "echo": False,
            "pool_pre_ping": True,
            "connect_args": connect_args,
        }
        if not is_sqlite:
            engine_kwargs.update(
                {
                    "pool_size": settings.db_pool_size,
                    "max_overflow": settings.db_max_overflow,
                    "pool_recycle": settings.db_pool_recycle_seconds,
                }
            )

        self._engine = create_async_engine(async_url, **engine_kwargs)
        self._session_factory = async_sessionmaker(
            bind=self._engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        self._dialect = self._engine.dialect.name
        logger.info(
            "Database engine configured",
            extra={"extra_fields": {"dialect": self._dialect}},
        )

    async def dispose(self) -> None:
        """Close all pooled connections cleanly on shutdown."""
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._session_factory = None
            self._dialect = None

    async def check_health(self) -> DatabaseHealthResult:
        """Execute `SELECT 1` to verify connectivity and measure latency."""
        if not self._engine:
            return DatabaseHealthResult(
                configured=False,
                connected=False,
                error="Database URL is not configured.",
            )

        start = time.perf_counter()
        try:
            async with self._engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            latency_ms = round((time.perf_counter() - start) * 1000, 2)
            return DatabaseHealthResult(
                configured=True,
                connected=True,
                latency_ms=latency_ms,
                dialect=self._dialect,
            )
        except Exception as exc:  # pragma: no cover - verified via test mock/failure case
            latency_ms = round((time.perf_counter() - start) * 1000, 2)
            logger.error(
                "Database health check failed",
                extra={"extra_fields": {"error_type": type(exc).__name__}},
            )
            return DatabaseHealthResult(
                configured=True,
                connected=False,
                latency_ms=latency_ms,
                dialect=self._dialect,
                error=type(exc).__name__,
            )


db_manager = DatabaseManager()


def init_database(settings: Settings | None = None) -> DatabaseManager:
    """Initialize global database manager from settings."""
    cfg = settings or get_settings()
    db_manager.configure(cfg)
    return db_manager


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency providing a scoped AsyncSession."""
    if db_manager.session_factory is None:
        raise RuntimeError("Database is not configured.")

    async with db_manager.session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
