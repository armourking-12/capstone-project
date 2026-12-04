"""Shared pytest fixtures for isolated unit and integration tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.database.base import Base
from app.database.connection import db_manager
from app.main import create_app


@pytest.fixture
def make_test_settings(tmp_path: Path):
    """Factory returning isolated Settings pointing to a temporary SQLite DB."""

    def _make(db_filename: str | None = "test_graphrag.db") -> Settings:
        db_url = f"sqlite+aiosqlite:///{(tmp_path / db_filename).as_posix()}" if db_filename else None
        return Settings(
            _env_file=None,  # type: ignore[call-arg]
            environment="test",
            log_format="json",
            graph_database_url=db_url,
        )

    return _make


@pytest.fixture
async def client_with_db(make_test_settings) -> AsyncIterator[AsyncClient]:
    """FastAPI AsyncClient backed by an isolated temporary SQLite database."""
    settings = make_test_settings("api_test.db")
    app = create_app(settings_override=settings)
    db_manager.configure(settings)
    assert db_manager.engine is not None
    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        yield client

    await db_manager.dispose()
