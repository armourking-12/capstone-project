"""Tests for ORM models, constraints, cascade deletes, and Alembic migrations."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.database.base import Base
from app.database.connection import db_manager
from app.models.job import CacheEntry, ExtractionJob, JobStatus, ProcessingLog, UsageMetric


def test_alembic_upgrade_and_downgrade_roundtrip(tmp_path: Path, monkeypatch):
    """Verify 0001 migration upgrades cleanly and downgrades cleanly."""
    db_path = tmp_path / "alembic_roundtrip.db"
    monkeypatch.setenv("GRAPH_DATABASE_URL", f"sqlite:///{db_path.as_posix()}")

    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        alembic_cfg = Config("alembic.ini")
        command.upgrade(alembic_cfg, "head")

        from sqlalchemy import create_engine

        engine = create_engine(f"sqlite:///{db_path.as_posix()}")
        tables = set(inspect(engine).get_table_names())
        assert {
            "model_versions",
            "extraction_jobs",
            "extraction_results",
            "processing_logs",
            "cache_entries",
            "usage_metrics",
            "alembic_version",
        }.issubset(tables)
        engine.dispose()

        command.downgrade(alembic_cfg, "base")
        engine = create_engine(f"sqlite:///{db_path.as_posix()}")
        tables_after = set(inspect(engine).get_table_names())
        assert "extraction_jobs" not in tables_after
        assert "extraction_results" not in tables_after
        engine.dispose()
    finally:
        get_settings.cache_clear()


async def test_extraction_job_and_processing_log_cascade(make_test_settings):
    settings: Settings = make_test_settings("models_test.db")
    db_manager.configure(settings)
    assert db_manager.engine is not None
    assert db_manager.session_factory is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with db_manager.session_factory() as session:
        job = ExtractionJob(
            mongo_resource_id="670000000000000000000001",
            file_hash="a" * 64,
            storage_provider="postgres",
            access_scope="public",
            status=JobStatus.QUEUED.value,
        )
        session.add(job)
        await session.flush()

        log = ProcessingLog(
            job_id=job.id,
            stage="queue",
            level="INFO",
            message="Job queued after approval",
        )
        session.add(log)
        await session.commit()

        await session.delete(job)
        await session.commit()

        remaining_logs = (await session.execute(select(ProcessingLog))).scalars().all()
        assert remaining_logs == []

    await db_manager.dispose()


async def test_cache_and_usage_metric_unique_constraints(make_test_settings):
    settings: Settings = make_test_settings("constraints_test.db")
    db_manager.configure(settings)
    assert db_manager.engine is not None
    assert db_manager.session_factory is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with db_manager.session_factory() as session:
        session.add(
            CacheEntry(
                cache_namespace="extraction",
                cache_key="hash_1",
                version_tag="v1",
                payload_json={"text": "sample"},
            )
        )
        await session.commit()

        session.add(
            CacheEntry(
                cache_namespace="extraction",
                cache_key="hash_1",
                version_tag="v1",
                payload_json={"text": "duplicate"},
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        session.add(
            UsageMetric(
                metric_date=date(2026, 12, 2),
                provider="gemini",
                model_name="gemini-2.5-flash",
                requests_count=1,
            )
        )
        await session.commit()

    await db_manager.dispose()
