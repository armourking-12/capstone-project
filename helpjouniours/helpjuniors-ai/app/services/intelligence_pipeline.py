"""Milestone 4 Document Intelligence orchestration pipeline with strict auth, cache & quotas."""

from __future__ import annotations

import hmac
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import AccessScope, authorize_resource_access
from app.core.config import Settings
from app.core.logging import get_logger, redact_sensitive_text
from app.models.job import ExtractionJob, ExtractionResult, JobStatus, ProcessingLog
from app.schemas.auth import AuthenticatedUser
from app.schemas.intelligence import (
    DocumentIntelligenceResult,
    IntelligenceDocumentSource,
    PersistedDocumentSummary,
)
from app.services.cache_service import (
    INTELLIGENCE_CACHE_NAMESPACE,
    NamespacedJsonCacheService,
    build_version_tag,
    compute_intelligence_cache_key,
)
from app.services.gemini_service import GeminiExtractionError
from app.services.intelligence_gemini_service import GeminiIntelligenceService
from app.services.intelligence_persistence import IntelligencePersistenceService
from app.services.usage_service import (
    BudgetReservation,
    QuotaBudgetExhaustedError,
    UsageBudgetService,
)

logger = get_logger(__name__)


@dataclass(frozen=True)
class IntelligenceRunOutcome:
    """Result of executing or reusing Milestone 4 intelligence for an extraction result."""

    job: ExtractionJob
    document_id: str
    summary: PersistedDocumentSummary
    payload: DocumentIntelligenceResult
    cache_hit: bool


def _verify_internal_handoff_if_required(
    *,
    settings: Settings,
    internal_token_header: str | None,
) -> None:
    if settings.is_production or not settings.allow_dev_extraction_input:
        expected_secret = settings.internal_api_secret.strip()
        if not expected_secret:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Intelligence processing requires verified server handoff configuration.",
            )
        if not internal_token_header or not hmac.compare_digest(
            internal_token_header.strip(), expected_secret
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Intelligence submission requires verified platform authorization handoff.",
            )


def authorize_intelligence_source(
    *,
    current_user: AuthenticatedUser,
    access_scope: str,
    owner_clerk_id: str | None,
    moderation_approved: bool,
) -> None:
    """Verify both ownership/public access scope AND moderation eligibility."""
    scope = (access_scope or "").strip().lower()
    if scope not in (AccessScope.PUBLIC.value, AccessScope.PRIVATE.value):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid document access scope.",
        )

    authorize_resource_access(
        user=current_user,
        access_scope=scope,
        is_approved=moderation_approved,
        owner_clerk_id=owner_clerk_id,
        conceal_private=False,
    )


class IntelligencePipelineService:
    """Orchestrates strict auth, caching, quotas, Gemini text inference, and persistence."""

    def __init__(
        self,
        settings: Settings,
        *,
        gemini_service: GeminiIntelligenceService | None = None,
        cache_service: NamespacedJsonCacheService | None = None,
        usage_service: UsageBudgetService | None = None,
        persistence_service: IntelligencePersistenceService | None = None,
    ) -> None:
        self._settings = settings
        self._gemini = gemini_service or GeminiIntelligenceService(settings)
        self._cache = cache_service or NamespacedJsonCacheService(
            INTELLIGENCE_CACHE_NAMESPACE
        )
        self._usage = usage_service or UsageBudgetService()
        self._persistence = persistence_service or IntelligencePersistenceService()

    async def process_document_intelligence(
        self,
        session: AsyncSession,
        *,
        current_user: AuthenticatedUser,
        extraction_job_id: str | None = None,
        extraction_result_id: str | None = None,
        mongo_resource_id: str | None = None,
        internal_token_header: str | None = None,
    ) -> IntelligenceRunOutcome:
        """Authorize caller against source job, check versioned cache, infer if needed, persist."""
        if not extraction_job_id and not extraction_result_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Either extraction_job_id or extraction_result_id is required.",
            )

        _verify_internal_handoff_if_required(
            settings=self._settings,
            internal_token_header=internal_token_header,
        )

        # Resolve source Milestone 3 job & result strictly from PostgreSQL (never trust client alone).
        source_job: ExtractionJob | None = None
        if extraction_job_id:
            source_job = await session.get(ExtractionJob, extraction_job_id)
            if source_job is None or source_job.job_type != "extraction":
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Source extraction job not found.",
                )
            if extraction_result_id and source_job.extraction_result_id != extraction_result_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Provided extraction_result_id does not match the source extraction job.",
                )
            extraction_result_id = source_job.extraction_result_id

        if not extraction_result_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Source extraction job does not yet have a completed extraction result.",
            )

        extraction_result = await session.get(ExtractionResult, extraction_result_id)
        if extraction_result is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Extraction result not found.",
            )

        if source_job is None:
            source_job = (
                await session.execute(
                    select(ExtractionJob)
                    .where(
                        ExtractionJob.job_type == "extraction",
                        ExtractionJob.extraction_result_id == extraction_result.id,
                    )
                    .order_by(ExtractionJob.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

        if source_job is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Source extraction job is missing; authorization cannot be verified.",
            )

        if mongo_resource_id and source_job.mongo_resource_id != mongo_resource_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="mongo_resource_id does not match the authorized extraction job.",
            )

        authorize_intelligence_source(
            current_user=current_user,
            access_scope=source_job.access_scope,
            owner_clerk_id=source_job.owner_clerk_id,
            moderation_approved=source_job.moderation_approved,
        )

        cache_key = compute_intelligence_cache_key(
            extraction_result_id=extraction_result.id,
            file_hash=extraction_result.file_hash,
            gemini_model=self._settings.gemini_model,
            prompt_version=self._settings.gemini_intelligence_prompt_version,
            schema_version=self._settings.gemini_intelligence_schema_version,
            max_output_tokens=self._settings.gemini_intelligence_max_output_tokens,
        )
        version_tag = build_version_tag(
            gemini_model=self._settings.gemini_model,
            prompt_version=self._settings.gemini_intelligence_prompt_version,
            schema_version=self._settings.gemini_intelligence_schema_version,
        )

        # Check existing AcademicDocument / versioned CacheEntry BEFORE creating/calling Gemini
        cached_payload_dict = await self._cache.get_cached_payload(
            session,
            cache_key=cache_key,
            version_tag=version_tag,
        )

        if cached_payload_dict is not None:
            validated_payload = DocumentIntelligenceResult.model_validate(cached_payload_dict)
            intel_job = await self._create_intelligence_job(
                session,
                source_job=source_job,
                extraction_result=extraction_result,
                cache_key=cache_key,
                status_val=JobStatus.COMPLETED.value,
                cache_hit=True,
                duration_ms=0,
            )
            source = IntelligenceDocumentSource(
                extraction_result_id=extraction_result.id,
                extraction_job_id=source_job.id,
                intelligence_job_id=intel_job.id,
                mongo_resource_id=source_job.mongo_resource_id,
                file_hash=extraction_result.file_hash,
                owner_clerk_id=source_job.owner_clerk_id,
                access_scope=source_job.access_scope,  # type: ignore[arg-type]
                moderation_approved=source_job.moderation_approved,
                intelligence_model=self._settings.gemini_model,
                prompt_version=self._settings.gemini_intelligence_prompt_version,
                schema_version=self._settings.gemini_intelligence_schema_version,
                cache_key=cache_key,
            )
            summary = await self._persistence.persist_document_intelligence(
                session,
                source=source,
                payload=validated_payload,
                commit=False,
            )
            await self._usage.record_cache_hit(
                session,
                provider="gemini",
                model_name=self._settings.gemini_model,
            )
            session.add(
                ProcessingLog(
                    job_id=intel_job.id,
                    stage="intelligence_cache",
                    level="INFO",
                    message="Served Milestone 4 document intelligence from versioned cache.",
                    details_json={
                        "document_id": summary.document_id,
                        "extraction_result_id": extraction_result.id,
                        "cache_hit": True,
                    },
                )
            )
            await session.commit()
            await session.refresh(intel_job)
            return IntelligenceRunOutcome(
                job=intel_job,
                document_id=summary.document_id,
                summary=summary,
                payload=validated_payload,
                cache_hit=True,
            )

        # Cache miss -> enforce daily/monthly budget & concurrency reservation
        try:
            await self._usage.assert_within_budget(
                session,
                settings=self._settings,
                model_name=self._settings.gemini_model,
                provider="gemini",
            )
        except QuotaBudgetExhaustedError as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
            ) from exc

        intel_job = await self._create_intelligence_job(
            session,
            source_job=source_job,
            extraction_result=extraction_result,
            cache_key=cache_key,
            status_val=JobStatus.PROCESSING.value,
            cache_hit=False,
            duration_ms=None,
        )
        intel_job.attempts = 1
        session.add(
            ProcessingLog(
                job_id=intel_job.id,
                stage="intelligence_start",
                level="INFO",
                message="Starting Milestone 4 Gemini document intelligence from cached M3 extraction.",
                details_json={"extraction_result_id": extraction_result.id},
            )
        )
        await session.commit()

        reservation: BudgetReservation | None = None
        try:
            self._gemini.ensure_ready()
            reservation = await self._usage.reserve_request_slot(
                session,
                settings=self._settings,
                model_name=self._settings.gemini_model,
                provider="gemini",
            )

            output = await self._gemini.extract_intelligence(
                extraction_json=extraction_result.result_json,
                document_title=source_job.document_title,
                mime_type=extraction_result.mime_type,
                page_count=extraction_result.page_count,
            )

            await self._usage.reconcile_reservation(
                session,
                reservation=reservation,
                settings=self._settings,
                success=True,
                input_tokens=output.input_tokens,
                output_tokens=output.output_tokens,
                pages_processed=0,
                cache_miss=True,
            )
            reservation = None

            await self._cache.store_payload(
                session,
                cache_key=cache_key,
                version_tag=version_tag,
                payload_json=output.result.model_dump(mode="json"),
                ttl_days=self._settings.intelligence_cache_ttl_days,
            )
            await session.commit()

            source = IntelligenceDocumentSource(
                extraction_result_id=extraction_result.id,
                extraction_job_id=source_job.id,
                intelligence_job_id=intel_job.id,
                mongo_resource_id=source_job.mongo_resource_id,
                file_hash=extraction_result.file_hash,
                owner_clerk_id=source_job.owner_clerk_id,
                access_scope=source_job.access_scope,  # type: ignore[arg-type]
                moderation_approved=source_job.moderation_approved,
                intelligence_model=output.model,
                prompt_version=self._settings.gemini_intelligence_prompt_version,
                schema_version=self._settings.gemini_intelligence_schema_version,
                cache_key=cache_key,
            )
            summary = await self._persistence.persist_document_intelligence(
                session,
                source=source,
                payload=output.result,
                commit=False,
            )

            intel_job.status = JobStatus.COMPLETED.value
            intel_job.cache_hit = False
            intel_job.processing_duration_ms = output.duration_ms
            session.add(
                ProcessingLog(
                    job_id=intel_job.id,
                    stage="intelligence_completed",
                    level="INFO",
                    message="Completed Milestone 4 document intelligence extraction.",
                    details_json={
                        "document_id": summary.document_id,
                        "concepts_created": summary.concepts_created,
                        "questions_created": summary.questions_created,
                        "relationships_created": summary.relationships_created,
                        "duration_ms": output.duration_ms,
                    },
                )
            )
            await session.commit()
            await session.refresh(intel_job)
            return IntelligenceRunOutcome(
                job=intel_job,
                document_id=summary.document_id,
                summary=summary,
                payload=output.result,
                cache_hit=False,
            )

        except QuotaBudgetExhaustedError as exc:
            intel_job.status = JobStatus.FAILED.value
            intel_job.last_error_code = "QUOTA_EXCEEDED"
            intel_job.last_error_message = redact_sensitive_text(str(exc))[:500]
            await session.commit()
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
            ) from exc

        except GeminiExtractionError as exc:
            if reservation is not None:
                if exc.error_code in ("GEMINI_DISABLED", "GEMINI_NOT_CONFIGURED"):
                    await self._usage.release_reservation(
                        session, reservation=reservation
                    )
                else:
                    await self._usage.reconcile_reservation(
                        session,
                        reservation=reservation,
                        settings=self._settings,
                        success=False,
                        input_tokens=None,
                        output_tokens=None,
                        pages_processed=0,
                        cache_miss=True,
                    )
            intel_job.status = JobStatus.FAILED.value
            intel_job.last_error_code = exc.error_code
            intel_job.last_error_message = redact_sensitive_text(exc.message)[:500]
            session.add(
                ProcessingLog(
                    job_id=intel_job.id,
                    stage="intelligence_failed",
                    level="ERROR",
                    message=redact_sensitive_text(exc.message)[:500],
                    details_json={"error_code": exc.error_code},
                )
            )
            await session.commit()
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        except Exception as exc:
            await session.rollback()
            if reservation is not None:
                await self._usage.reconcile_reservation(
                    session,
                    reservation=reservation,
                    settings=self._settings,
                    success=False,
                    input_tokens=None,
                    output_tokens=None,
                    pages_processed=0,
                    cache_miss=True,
                )
            failed_job = await session.get(ExtractionJob, intel_job.id)
            if failed_job is not None:
                failed_job.status = JobStatus.FAILED.value
                failed_job.last_error_code = "INTELLIGENCE_INTERNAL_ERROR"
                failed_job.last_error_message = redact_sensitive_text(
                    "Unexpected error during intelligence processing."
                )
                session.add(
                    ProcessingLog(
                        job_id=failed_job.id,
                        stage="intelligence_failed",
                        level="ERROR",
                        message="Unexpected error during intelligence processing.",
                    )
                )
                await session.commit()
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Unexpected error during document intelligence processing.",
            ) from exc

    async def _create_intelligence_job(
        self,
        session: AsyncSession,
        *,
        source_job: ExtractionJob,
        extraction_result: ExtractionResult,
        cache_key: str,
        status_val: str,
        cache_hit: bool,
        duration_ms: int | None,
    ) -> ExtractionJob:
        intel_job = ExtractionJob(
            job_type="intelligence",
            mongo_resource_id=source_job.mongo_resource_id,
            file_hash=extraction_result.file_hash,
            storage_provider="extraction_result",
            access_scope=source_job.access_scope,
            owner_clerk_id=source_job.owner_clerk_id,
            document_title=source_job.document_title,
            mime_type=extraction_result.mime_type,
            file_size_bytes=extraction_result.file_size_bytes,
            moderation_approved=source_job.moderation_approved,
            privacy_consent_granted=source_job.privacy_consent_granted,
            cache_key=cache_key,
            extraction_result_id=extraction_result.id,
            processing_duration_ms=duration_ms,
            cache_hit=cache_hit,
            status=status_val,
            pages_total=extraction_result.page_count,
            pages_completed=extraction_result.page_count or 0,
        )
        session.add(intel_job)
        await session.flush()
        return intel_job
