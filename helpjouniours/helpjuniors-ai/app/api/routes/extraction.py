"""Authenticated API routes for Milestone 3 Gemini document extraction jobs."""

from __future__ import annotations

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.core.authorization import assert_resource_owner, authorize_resource_access
from app.core.config import Settings, get_settings
from app.database.connection import db_manager, get_db_session
from app.models.job import ExtractionJob, ExtractionResult, JobStatus, ProcessingLog
from app.schemas.auth import AuthenticatedUser
from app.schemas.extraction import ExtractionJobResponse, ExtractionJobResultResponse
from app.services.extraction_pipeline import (
    ExtractionPipelineService,
    build_job_result_response,
    job_to_response,
)
from app.services.gemini_service import GeminiExtractionService
from app.workers.extraction_worker import ExtractionWorker

router = APIRouter(prefix="/api/v1/extraction", tags=["Document Extraction"])


def get_gemini_service(settings: Settings = Depends(get_settings)) -> GeminiExtractionService:
    """Dependency factory allowing clean Gemini mocking in automated tests."""
    return GeminiExtractionService(settings)


@router.post(
    "/jobs",
    response_model=ExtractionJobResponse,
    summary="Submit an eligible academic document for Gemini extraction",
)
async def create_extraction_job(
    response: Response,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    mongo_resource_id: str = Form(..., min_length=1, max_length=64),
    access_scope: str = Form(default="public"),
    moderation_approved: bool = Form(default=False),
    privacy_consent_granted: bool = Form(default=False),
    document_title: str | None = Form(default=None, max_length=255),
    storage_provider: str = Form(default="local_dev", max_length=32),
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
    current_user: AuthenticatedUser = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    session: AsyncSession = Depends(get_db_session),
    gemini_service: GeminiExtractionService = Depends(get_gemini_service),
) -> ExtractionJobResponse:
    """Validate document & eligibility, reuse cache/active jobs, or queue background extraction."""
    max_bytes = settings.max_file_size_mb * 1024 * 1024
    raw_bytes = await file.read(max_bytes + 1)
    declared_mime = file.content_type or "application/octet-stream"

    pipeline = ExtractionPipelineService(settings, gemini_service=gemini_service)
    outcome, validated_bytes = await pipeline.submit_document_job(
        session,
        current_user=current_user,
        file_bytes=raw_bytes,
        declared_mime_type=declared_mime,
        mongo_resource_id=mongo_resource_id,
        storage_provider=storage_provider,
        document_title=document_title,
        access_scope=access_scope,
        moderation_approved=moderation_approved,
        privacy_consent_granted=privacy_consent_granted,
        internal_token_header=x_internal_token,
    )

    if outcome.should_enqueue_background:
        if db_manager.session_factory is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Database session factory is not initialized.",
            )
        worker = ExtractionWorker(
            settings,
            session_factory=db_manager.session_factory,
            gemini_service=gemini_service,
        )
        background_tasks.add_task(
            worker.process_job,
            job_id=outcome.job.id,
            file_bytes=validated_bytes,
        )
        response.status_code = status.HTTP_202_ACCEPTED
    elif outcome.job.status == JobStatus.COMPLETED.value:
        response.status_code = status.HTTP_200_OK
    else:
        response.status_code = status.HTTP_202_ACCEPTED

    return job_to_response(outcome.job)


@router.get(
    "/jobs/{job_id}",
    response_model=ExtractionJobResponse,
    summary="Get extraction job status",
)
async def get_extraction_job(
    job_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ExtractionJobResponse:
    job = (
        await session.execute(select(ExtractionJob).where(ExtractionJob.id == job_id))
    ).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Extraction job not found.")

    authorize_resource_access(
        user=current_user,
        access_scope=job.access_scope,
        is_approved=job.moderation_approved,
        owner_clerk_id=job.owner_clerk_id,
        require_ownership=False,
        conceal_private=True,
    )
    return job_to_response(job)


@router.get(
    "/jobs/{job_id}/result",
    response_model=ExtractionJobResultResponse,
    summary="Get validated structured extraction output for a completed job",
)
async def get_extraction_job_result(
    job_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ExtractionJobResultResponse:
    job = (
        await session.execute(select(ExtractionJob).where(ExtractionJob.id == job_id))
    ).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Extraction job not found.")

    authorize_resource_access(
        user=current_user,
        access_scope=job.access_scope,
        is_approved=job.moderation_approved,
        owner_clerk_id=job.owner_clerk_id,
        require_ownership=False,
        conceal_private=True,
    )

    if job.status != JobStatus.COMPLETED.value or not job.extraction_result_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error_code": "EXTRACTION_NOT_COMPLETED",
                "status": job.status,
                "message": "Extraction result is not available yet.",
            },
        )

    result = (
        await session.execute(
            select(ExtractionResult).where(ExtractionResult.id == job.extraction_result_id)
        )
    ).scalar_one_or_none()
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Extraction result record not found.",
        )

    return build_job_result_response(job=job, result=result)


@router.post(
    "/jobs/{job_id}/cancel",
    response_model=ExtractionJobResponse,
    summary="Cancel a pending extraction job owned by the authenticated user",
)
async def cancel_extraction_job(
    job_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ExtractionJobResponse:
    job = (
        await session.execute(select(ExtractionJob).where(ExtractionJob.id == job_id))
    ).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Extraction job not found.")

    assert_resource_owner(current_user, job.owner_clerk_id)

    if job.status not in (JobStatus.PENDING.value, JobStatus.QUEUED.value):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot cancel job in '{job.status}' state.",
        )

    job.status = JobStatus.CANCELLED.value
    session.add(
        ProcessingLog(
            job_id=job.id,
            stage="cancel",
            level="INFO",
            message="Extraction job cancelled by owner before processing.",
        )
    )
    await session.commit()
    await session.refresh(job)
    return job_to_response(job)
