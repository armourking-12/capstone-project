"""Local asyncio/PostgreSQL extraction worker preventing concurrent double-claims."""

from __future__ import annotations

import asyncio
import os
import socket
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import get_logger
from app.models.job import ExtractionJob, JobStatus
from app.services.extraction_pipeline import ExtractionPipelineService
from app.services.gemini_service import GeminiExtractionService

logger = get_logger(__name__)


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


class ExtractionWorker:
    """Claims pending jobs atomically and executes Gemini extraction with bounded concurrency."""

    def __init__(
        self,
        settings: Settings,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        gemini_service: GeminiExtractionService | None = None,
        max_concurrency: int = 2,
        worker_id: str | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._pipeline = ExtractionPipelineService(
            settings,
            gemini_service=gemini_service,
        )
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._worker_id = worker_id or default_worker_id()

    async def claim_job(
        self,
        session: AsyncSession,
        *,
        job_id: str,
        lock_seconds: int = 180,
    ) -> ExtractionJob | None:
        """Atomically transition a pending/queued job to processing for exactly one worker."""
        now = datetime.now(timezone.utc)
        lock_until = now + timedelta(seconds=lock_seconds)

        stmt = (
            update(ExtractionJob)
            .where(
                ExtractionJob.id == job_id,
                ExtractionJob.job_type == "extraction",
                ExtractionJob.status.in_([JobStatus.PENDING.value, JobStatus.QUEUED.value]),
            )
            .values(
                status=JobStatus.PROCESSING.value,
                locked_by=self._worker_id,
                locked_until=lock_until,
                attempts=ExtractionJob.attempts + 1,
            )
        )
        result = await session.execute(stmt)
        await session.commit()
        if result.rowcount != 1:
            return None

        job_stmt = select(ExtractionJob).where(ExtractionJob.id == job_id)
        return (await session.execute(job_stmt)).scalar_one_or_none()

    async def process_job(self, *, job_id: str, file_bytes: bytes) -> ExtractionJob | None:
        """Claim and process a single job safely under the worker concurrency semaphore."""
        async with self._semaphore:
            async with self._session_factory() as session:
                claimed = await self.claim_job(session, job_id=job_id)
                if claimed is None:
                    logger.info(
                        "Skipped job already claimed or completed",
                        extra={"extra_fields": {"job_id": job_id}},
                    )
                    return None
                return await self._pipeline.execute_claimed_job(
                    session,
                    job=claimed,
                    file_bytes=file_bytes,
                )
