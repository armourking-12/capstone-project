"""Idempotent Gemini document extraction pipeline with caching, dedup, and budget guards."""

from __future__ import annotations

import hmac
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import AccessScope
from app.core.config import Settings
from app.core.limits import CostAndQuotaLimits
from app.core.logging import get_logger, redact_sensitive_text
from app.models.job import ExtractionJob, ExtractionResult, JobStatus, ProcessingLog
from app.schemas.auth import AuthenticatedUser
from app.schemas.extraction import (
    DocumentExtractionResult,
    ExtractionJobResponse,
    ExtractionJobResultResponse,
    ExtractionUsageSummary,
)
from app.services.cache_service import (
    ExtractionCacheService,
    build_version_tag,
    compute_extraction_cache_key,
)
from app.services.document_validator import DocumentValidationError, validate_document_bytes
from app.services.gemini_service import (
    GeminiExtractionError,
    GeminiExtractionService,
)
from app.services.usage_service import (
    QuotaBudgetExhaustedError,
    UsageBudgetService,
    compute_estimated_cost_usd,
)

logger = get_logger(__name__)


@dataclass(frozen=True)
class JobSubmissionOutcome:
    """Outcome of submitting a document for Gemini extraction."""

    job: ExtractionJob
    should_enqueue_background: bool
    deduplicated_existing_job: bool


def verify_submission_eligibility(
    *,
    settings: Settings,
    current_user: AuthenticatedUser,
    access_scope: str,
    moderation_approved: bool,
    privacy_consent_granted: bool,
    internal_token_header: str | None,
) -> None:
    """Enforce zero-trust moderation, visibility, consent, and dev/prod isolation."""
    if settings.is_production or not settings.allow_dev_extraction_input:
        expected_secret = settings.internal_api_secret.strip()
        if not expected_secret:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Extraction submission requires verified server handoff configuration.",
            )
        if not internal_token_header or not hmac.compare_digest(
            internal_token_header.strip(), expected_secret
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Direct extraction submission requires verified platform moderation handoff.",
            )

    normalized_scope = access_scope.strip().lower()
    if normalized_scope != AccessScope.PUBLIC.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Private documents cannot be sent to Gemini extraction.",
        )

    if not moderation_approved:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only moderator-approved documents may enter the extraction pipeline.",
        )

    if not privacy_consent_granted:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Explicit AI-processing privacy consent is required before Gemini extraction.",
        )

    # Verified caller identity is always present; never read from request body.
    assert current_user.clerk_user_id


def job_to_response(job: ExtractionJob) -> ExtractionJobResponse:
    return ExtractionJobResponse(
        job_id=job.id,
        mongo_resource_id=job.mongo_resource_id,
        file_hash=job.file_hash,
        access_scope=job.access_scope,
        status=job.status,
        attempts=job.attempts,
        pages_total=job.pages_total,
        cache_hit=job.cache_hit,
        extraction_result_id=job.extraction_result_id,
        processing_duration_ms=job.processing_duration_ms,
        error_code=job.last_error_code,
        error_message=job.last_error_message,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


def build_job_result_response(
    *,
    job: ExtractionJob,
    result: ExtractionResult,
) -> ExtractionJobResultResponse:
    validated_extraction = DocumentExtractionResult.model_validate(result.result_json)
    return ExtractionJobResultResponse(
        job_id=job.id,
        status=job.status,
        cache_hit=job.cache_hit,
        usage=ExtractionUsageSummary(
            gemini_model=result.gemini_model,
            prompt_version=result.prompt_version,
            schema_version=result.schema_version,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            total_tokens=result.total_tokens,
            estimated_cost_usd=result.estimated_cost_usd,
            processing_duration_ms=job.processing_duration_ms
            if job.cache_hit
            else result.processing_duration_ms,
            cache_hit=job.cache_hit,
        ),
        extraction=validated_extraction,
    )


class ExtractionPipelineService:
    """Coordinates validation, cache lookup, deduplication, budget checks, and job creation."""

    def __init__(
        self,
        settings: Settings,
        *,
        gemini_service: GeminiExtractionService | None = None,
        cache_service: ExtractionCacheService | None = None,
        usage_service: UsageBudgetService | None = None,
    ) -> None:
        self._settings = settings
        self._gemini = gemini_service or GeminiExtractionService(settings)
        self._cache = cache_service or ExtractionCacheService()
        self._usage = usage_service or UsageBudgetService()

    async def submit_document_job(
        self,
        session: AsyncSession,
        *,
        current_user: AuthenticatedUser,
        file_bytes: bytes,
        declared_mime_type: str,
        mongo_resource_id: str,
        storage_provider: str = "local_dev",
        document_title: str | None = None,
        access_scope: str = AccessScope.PUBLIC.value,
        moderation_approved: bool = False,
        privacy_consent_granted: bool = False,
        internal_token_header: str | None = None,
    ) -> tuple[JobSubmissionOutcome, bytes]:
        verify_submission_eligibility(
            settings=self._settings,
            current_user=current_user,
            access_scope=access_scope,
            moderation_approved=moderation_approved,
            privacy_consent_granted=privacy_consent_granted,
            internal_token_header=internal_token_header,
        )

        limits = CostAndQuotaLimits.from_settings(self._settings)
        try:
            validated = validate_document_bytes(
                file_bytes,
                declared_mime_type=declared_mime_type,
                max_file_size_bytes=limits.max_file_size_bytes,
                max_pages_per_document=limits.max_pages_per_document,
            )
        except DocumentValidationError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"error_code": exc.error_code, "message": exc.message},
            ) from exc

        cache_key = compute_extraction_cache_key(
            file_hash=validated.file_hash,
            gemini_model=self._settings.gemini_model,
            prompt_version=self._settings.gemini_extraction_prompt_version,
            schema_version=self._settings.gemini_extraction_schema_version,
            max_output_tokens=self._settings.gemini_max_output_tokens,
        )
        version_tag = build_version_tag(
            gemini_model=self._settings.gemini_model,
            prompt_version=self._settings.gemini_extraction_prompt_version,
            schema_version=self._settings.gemini_extraction_schema_version,
        )

        # 1. Check Extraction Cache first (avoids Gemini quota & latency completely)
        cached_result = await self._cache.get_cached_result(
            session,
            cache_key=cache_key,
            version_tag=version_tag,
        )
        if cached_result is not None:
            await self._usage.record_cache_hit(
                session, model_name=self._settings.gemini_model
            )
            job = ExtractionJob(
                mongo_resource_id=mongo_resource_id.strip(),
                file_hash=validated.file_hash,
                storage_provider=storage_provider.strip(),
                access_scope=AccessScope.PUBLIC.value,
                owner_clerk_id=current_user.clerk_user_id,
                document_title=document_title,
                mime_type=validated.mime_type,
                file_size_bytes=validated.file_size_bytes,
                moderation_approved=True,
                privacy_consent_granted=True,
                cache_key=cache_key,
                extraction_result_id=cached_result.id,
                processing_duration_ms=0,
                cache_hit=True,
                status=JobStatus.COMPLETED.value,
                pages_total=validated.page_count,
                pages_completed=validated.page_count,
            )
            session.add(job)
            await session.flush()
            session.add(
                ProcessingLog(
                    job_id=job.id,
                    stage="cache",
                    level="INFO",
                    message="Reused cached Gemini extraction result without API call.",
                    details_json={"cache_hit": True, "page_count": validated.page_count},
                )
            )
            await session.commit()
            await session.refresh(job)
            return (
                JobSubmissionOutcome(
                    job=job,
                    should_enqueue_background=False,
                    deduplicated_existing_job=False,
                ),
                validated.file_bytes,
            )

        # 2. Prevent duplicate concurrent active jobs for identical content + config
        active_stmt = select(ExtractionJob).where(
            ExtractionJob.file_hash == validated.file_hash,
            ExtractionJob.cache_key == cache_key,
            ExtractionJob.status.in_(
                [JobStatus.PENDING.value, JobStatus.QUEUED.value, JobStatus.PROCESSING.value]
            ),
        )
        existing_active = (await session.execute(active_stmt)).scalar_one_or_none()
        if existing_active is not None:
            return (
                JobSubmissionOutcome(
                    job=existing_active,
                    should_enqueue_background=False,
                    deduplicated_existing_job=True,
                ),
                validated.file_bytes,
            )

        # 3. Verify Gemini is enabled/configured & daily/monthly budget is available
        try:
            self._gemini.ensure_ready()
        except GeminiExtractionError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"error_code": exc.error_code, "message": exc.message},
            ) from exc

        try:
            await self._usage.assert_within_budget(
                session,
                settings=self._settings,
                model_name=self._settings.gemini_model,
            )
        except QuotaBudgetExhaustedError as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={"error_code": exc.error_code, "message": exc.message},
            ) from exc

        # 4. Create pending extraction job atomically
        job = ExtractionJob(
            mongo_resource_id=mongo_resource_id.strip(),
            file_hash=validated.file_hash,
            storage_provider=storage_provider.strip(),
            access_scope=AccessScope.PUBLIC.value,
            owner_clerk_id=current_user.clerk_user_id,
            document_title=document_title,
            mime_type=validated.mime_type,
            file_size_bytes=validated.file_size_bytes,
            moderation_approved=True,
            privacy_consent_granted=True,
            cache_key=cache_key,
            status=JobStatus.PENDING.value,
            pages_total=validated.page_count,
            max_attempts=1 + self._settings.gemini_max_retries,
        )
        session.add(job)
        try:
            await session.flush()
            session.add(
                ProcessingLog(
                    job_id=job.id,
                    stage="submit",
                    level="INFO",
                    message="Extraction job queued for Gemini processing.",
                    details_json={
                        "mime_type": validated.mime_type,
                        "file_size_bytes": validated.file_size_bytes,
                        "page_count": validated.page_count,
                    },
                )
            )
            await session.commit()
            await session.refresh(job)
            return (
                JobSubmissionOutcome(
                    job=job,
                    should_enqueue_background=True,
                    deduplicated_existing_job=False,
                ),
                validated.file_bytes,
            )
        except IntegrityError:
            await session.rollback()
            raced_job = (await session.execute(active_stmt)).scalar_one()
            return (
                JobSubmissionOutcome(
                    job=raced_job,
                    should_enqueue_background=False,
                    deduplicated_existing_job=True,
                ),
                validated.file_bytes,
            )

    async def execute_claimed_job(
        self,
        session: AsyncSession,
        *,
        job: ExtractionJob,
        file_bytes: bytes,
    ) -> ExtractionJob:
        """Execute Gemini extraction for a claimed job, updating cache, usage, and status."""
        assert job.cache_key and job.mime_type and job.file_size_bytes is not None
        version_tag = build_version_tag(
            gemini_model=self._settings.gemini_model,
            prompt_version=self._settings.gemini_extraction_prompt_version,
            schema_version=self._settings.gemini_extraction_schema_version,
        )

        # Double-check cache in case another job completed while this job waited in queue
        cached_result = await self._cache.get_cached_result(
            session,
            cache_key=job.cache_key,
            version_tag=version_tag,
        )
        if cached_result is not None:
            await self._usage.record_cache_hit(
                session, model_name=self._settings.gemini_model
            )
            job.status = JobStatus.COMPLETED.value
            job.extraction_result_id = cached_result.id
            job.cache_hit = True
            job.processing_duration_ms = 0
            job.pages_completed = job.pages_total or 1
            job.locked_by = None
            job.locked_until = None
            session.add(
                ProcessingLog(
                    job_id=job.id,
                    stage="cache",
                    level="INFO",
                    message="Reused cached extraction result during worker execution.",
                )
            )
            await session.commit()
            await session.refresh(job)
            return job

        reservation = None
        gemini_invoked = False
        try:
            reservation = await self._usage.reserve_request_slot(
                session,
                settings=self._settings,
                model_name=self._settings.gemini_model,
            )
            self._gemini.ensure_ready()
            gemini_invoked = True
            output = await self._gemini.extract_document(
                file_bytes=file_bytes,
                mime_type=job.mime_type,
            )
        except QuotaBudgetExhaustedError as exc:
            job.status = JobStatus.FAILED.value
            job.last_error_code = exc.error_code
            job.last_error_message = redact_sensitive_text(exc.message)
            job.locked_by = None
            job.locked_until = None
            session.add(
                ProcessingLog(
                    job_id=job.id,
                    stage="budget",
                    level="WARNING",
                    message=job.last_error_message,
                )
            )
            await session.commit()
            await session.refresh(job)
            return job
        except GeminiExtractionError as exc:
            if reservation is not None:
                if not gemini_invoked or exc.error_code in ("GEMINI_DISABLED", "GEMINI_NOT_CONFIGURED"):
                    await self._usage.release_reservation(session, reservation=reservation)
                else:
                    await self._usage.reconcile_reservation(
                        session,
                        reservation=reservation,
                        settings=self._settings,
                        success=False,
                        input_tokens=None,
                        output_tokens=None,
                        pages_processed=0,
                    )
            job.status = JobStatus.FAILED.value
            job.last_error_code = exc.error_code
            job.last_error_message = redact_sensitive_text(exc.message)
            job.locked_by = None
            job.locked_until = None
            session.add(
                ProcessingLog(
                    job_id=job.id,
                    stage="gemini",
                    level="ERROR",
                    message=job.last_error_message,
                    details_json={"error_code": exc.error_code},
                )
            )
            await session.commit()
            await session.refresh(job)
            return job
        except Exception as exc:
            if reservation is not None and not gemini_invoked:
                await self._usage.release_reservation(session, reservation=reservation)
            elif reservation is not None:
                await self._usage.reconcile_reservation(
                    session,
                    reservation=reservation,
                    settings=self._settings,
                    success=False,
                    input_tokens=None,
                    output_tokens=None,
                    pages_processed=0,
                )
            logger.error(
                "Unexpected extraction worker failure",
                extra={"extra_fields": {"job_id": job.id, "error_type": type(exc).__name__}},
            )
            job.status = JobStatus.FAILED.value
            job.last_error_code = "EXTRACTION_INTERNAL_ERROR"
            job.last_error_message = "Unexpected failure during document extraction."
            job.locked_by = None
            job.locked_until = None
            session.add(
                ProcessingLog(
                    job_id=job.id,
                    stage="worker",
                    level="ERROR",
                    message=job.last_error_message,
                )
            )
            await session.commit()
            await session.refresh(job)
            return job

        # Persist validated ExtractionResult + CacheEntry + UsageMetric (reconciling reservation)
        estimated_cost = compute_estimated_cost_usd(
            settings=self._settings,
            input_tokens=output.input_tokens,
            output_tokens=output.output_tokens,
        )
        extraction_record = ExtractionResult(
            file_hash=job.file_hash,
            cache_key=job.cache_key,
            gemini_model=output.model,
            prompt_version=self._settings.gemini_extraction_prompt_version,
            schema_version=self._settings.gemini_extraction_schema_version,
            mime_type=job.mime_type,
            file_size_bytes=job.file_size_bytes,
            page_count=output.result.page_count or job.pages_total,
            result_json=output.result.model_dump(mode="json"),
            warnings_json=[w.model_dump(mode="json") for w in output.result.warnings],
            input_tokens=output.input_tokens,
            output_tokens=output.output_tokens,
            total_tokens=output.total_tokens,
            estimated_cost_usd=estimated_cost,
            processing_duration_ms=output.duration_ms,
        )
        persisted_result = await self._cache.store_result(
            session,
            result=extraction_record,
            version_tag=version_tag,
            ttl_days=self._settings.extraction_cache_ttl_days,
        )
        pages_processed = output.result.page_count or job.pages_total or 1
        await self._usage.reconcile_reservation(
            session,
            reservation=reservation,
            settings=self._settings,
            success=True,
            input_tokens=output.input_tokens,
            output_tokens=output.output_tokens,
            pages_processed=pages_processed,
        )

        job.status = JobStatus.COMPLETED.value
        job.extraction_result_id = persisted_result.id
        job.cache_hit = False
        job.processing_duration_ms = output.duration_ms
        job.pages_completed = pages_processed
        job.last_error_code = None
        job.last_error_message = None
        job.locked_by = None
        job.locked_until = None
        session.add(
            ProcessingLog(
                job_id=job.id,
                stage="completed",
                level="INFO",
                message="Gemini document extraction completed and cached.",
                details_json={
                    "duration_ms": output.duration_ms,
                    "input_tokens": output.input_tokens,
                    "output_tokens": output.output_tokens,
                    "pages_processed": pages_processed,
                },
            )
        )
        await session.commit()
        await session.refresh(job)
        return job
