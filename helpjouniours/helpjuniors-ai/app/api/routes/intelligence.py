"""Authenticated API routes for Milestone 4 Document Intelligence."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.core.config import Settings, get_settings
from app.database.connection import get_db_session
from app.models.intelligence import AcademicDocument
from app.models.job import ExtractionJob
from app.schemas.auth import AuthenticatedUser
from app.schemas.intelligence import (
    ConceptDetailResponse,
    ConceptMentionView,
    ConceptRelationshipView,
    DocumentIntelligenceResult,
    DocumentKnowledgeResponse,
    IntelligenceJobCreateRequest,
    IntelligenceJobResponse,
    IntelligenceJobResultResponse,
    QuestionView,
)
from app.services.cache_service import (
    INTELLIGENCE_CACHE_NAMESPACE,
    NamespacedJsonCacheService,
    build_version_tag,
)
from app.services.intelligence_gemini_service import GeminiIntelligenceService
from app.services.intelligence_pipeline import (
    IntelligencePipelineService,
    authorize_intelligence_source,
)
from app.services.intelligence_query_service import (
    get_authorized_document_by_id,
    get_authorized_document_by_resource_id,
    load_authorized_concept_detail,
    load_document_knowledge,
    load_document_questions,
)

router = APIRouter(prefix="/api/v1/intelligence", tags=["Document Intelligence"])


def get_intelligence_gemini_service(
    settings: Settings = Depends(get_settings),
) -> GeminiIntelligenceService:
    """Dependency factory allowing clean Gemini mocking in automated tests."""
    return GeminiIntelligenceService(settings)


def _intel_job_to_response(
    job: ExtractionJob, *, document_id: str | None = None
) -> IntelligenceJobResponse:
    return IntelligenceJobResponse(
        job_id=job.id,
        extraction_result_id=job.extraction_result_id,
        document_id=document_id,
        mongo_resource_id=job.mongo_resource_id,
        access_scope=job.access_scope,
        status=job.status,
        cache_hit=job.cache_hit,
        processing_duration_ms=job.processing_duration_ms,
        error_code=job.last_error_code,
        error_message=job.last_error_message,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


@router.post(
    "/jobs",
    response_model=IntelligenceJobResponse,
    summary="Generate or reuse normalized document intelligence from a Milestone 3 extraction",
)
async def create_intelligence_job(
    body: IntelligenceJobCreateRequest,
    response: Response,
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
    current_user: AuthenticatedUser = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    session: AsyncSession = Depends(get_db_session),
    gemini_service: GeminiIntelligenceService = Depends(get_intelligence_gemini_service),
) -> IntelligenceJobResponse:
    pipeline = IntelligencePipelineService(settings, gemini_service=gemini_service)
    outcome = await pipeline.process_document_intelligence(
        session,
        current_user=current_user,
        extraction_job_id=body.extraction_job_id,
        extraction_result_id=body.extraction_result_id,
        mongo_resource_id=body.mongo_resource_id,
        internal_token_header=x_internal_token,
    )
    response.status_code = status.HTTP_200_OK
    return _intel_job_to_response(outcome.job, document_id=outcome.document_id)


@router.get(
    "/jobs/{job_id}",
    response_model=IntelligenceJobResponse,
    summary="Get Milestone 4 intelligence job status",
)
async def get_intelligence_job(
    job_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> IntelligenceJobResponse:
    job = (
        await session.execute(
            select(ExtractionJob).where(
                ExtractionJob.id == job_id,
                ExtractionJob.job_type == "intelligence",
            )
        )
    ).scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Intelligence job not found.",
        )

    authorize_intelligence_source(
        current_user=current_user,
        access_scope=job.access_scope,
        owner_clerk_id=job.owner_clerk_id,
        moderation_approved=job.moderation_approved,
    )

    doc_id = (
        await session.execute(
            select(AcademicDocument.id).where(
                AcademicDocument.extraction_result_id == job.extraction_result_id
            )
        )
    ).scalar_one_or_none()
    return _intel_job_to_response(job, document_id=doc_id)


@router.get(
    "/jobs/{job_id}/result",
    response_model=IntelligenceJobResultResponse,
    summary="Get completed intelligence payload for an intelligence job",
)
async def get_intelligence_job_result(
    job_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    session: AsyncSession = Depends(get_db_session),
) -> IntelligenceJobResultResponse:
    job = (
        await session.execute(
            select(ExtractionJob).where(
                ExtractionJob.id == job_id,
                ExtractionJob.job_type == "intelligence",
            )
        )
    ).scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Intelligence job not found.",
        )

    authorize_intelligence_source(
        current_user=current_user,
        access_scope=job.access_scope,
        owner_clerk_id=job.owner_clerk_id,
        moderation_approved=job.moderation_approved,
    )

    if not job.extraction_result_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Intelligence job has no associated extraction result.",
        )

    doc = (
        await session.execute(
            select(AcademicDocument).where(
                AcademicDocument.extraction_result_id == job.extraction_result_id
            )
        )
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Intelligence processing has not produced a persisted document yet.",
        )

    cache = NamespacedJsonCacheService(INTELLIGENCE_CACHE_NAMESPACE)
    version_tag = build_version_tag(
        gemini_model=doc.intelligence_model or settings.gemini_model,
        prompt_version=doc.prompt_version or settings.gemini_intelligence_prompt_version,
        schema_version=doc.schema_version or settings.gemini_intelligence_schema_version,
    )
    cached_payload = (
        await cache.get_cached_payload(
            session,
            cache_key=job.cache_key or doc.cache_key or "",
            version_tag=version_tag,
        )
        if (job.cache_key or doc.cache_key)
        else None
    )
    if cached_payload is not None:
        intelligence_payload = DocumentIntelligenceResult.model_validate(cached_payload)
    else:
        knowledge = await load_document_knowledge(session, doc=doc)
        intelligence_payload = DocumentIntelligenceResult(
            metadata={
                "document_title": knowledge.document_title,
                "document_type": knowledge.document_type,
                "university_subject": {
                    "university_name": knowledge.university_name,
                    "subject_name": knowledge.subject_name,
                    "subject_code": knowledge.course_code,
                },
                "exam_year": knowledge.exam_year,
                "semester": knowledge.semester,
                "summary": knowledge.summary,
                "confidence_score": knowledge.confidence_score,
            },
            topics=[
                {
                    "name": t.name,
                    "module_number": t.module_number,
                    "description": t.description,
                    "aliases": t.aliases,
                }
                for t in knowledge.topics
            ],
            concepts=[
                {
                    "name": c.name,
                    "concept_type": c.concept_type,
                    "canonical_summary": c.canonical_summary,
                    "aliases": c.aliases,
                    "mention_role": c.mention_role,
                    "page_number": c.page_number,
                    "page_numbers": c.page_numbers,
                    "evidence_text": c.evidence_text,
                    "confidence_score": c.confidence_score,
                }
                for c in knowledge.concepts
            ],
            concept_relationships=[
                {
                    "source_concept_name": r.source_concept_name,
                    "target_concept_name": r.target_concept_name,
                    "relationship_type": r.relationship_type,
                    "page_number": r.page_number,
                    "evidence_text": r.evidence_text or "Document evidence",
                    "confidence_score": r.confidence_score,
                }
                for r in knowledge.relationships
            ],
            questions=[
                {
                    "question_number": q.question_number,
                    "question_text": q.question_text,
                    "answer_text": q.answer_text,
                    "question_type": q.question_type,
                    "marks": q.marks,
                    "difficulty": q.difficulty,
                    "bloom_level": q.bloom_level,
                    "page_number": q.page_number,
                    "evidence_text": q.evidence_text,
                    "confidence_score": q.confidence_score,
                }
                for q in knowledge.questions
            ],
        )

    return IntelligenceJobResultResponse(
        job_id=job.id,
        document_id=doc.id,
        status=job.status,
        cache_hit=job.cache_hit,
        intelligence=intelligence_payload,
    )


@router.get(
    "/documents/by-resource/{mongo_resource_id}",
    response_model=DocumentKnowledgeResponse,
    summary="Fetch authorized normalized knowledge for a website MongoDB resource ID",
)
async def get_document_knowledge_by_resource(
    mongo_resource_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DocumentKnowledgeResponse:
    doc = await get_authorized_document_by_resource_id(
        session,
        mongo_resource_id=mongo_resource_id,
        current_user=current_user,
    )
    return await load_document_knowledge(session, doc=doc)


@router.get(
    "/documents/{document_id}/knowledge",
    response_model=DocumentKnowledgeResponse,
    summary="Fetch normalized document knowledge",
)
async def get_document_knowledge(
    document_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DocumentKnowledgeResponse:
    doc = await get_authorized_document_by_id(
        session,
        document_id=document_id,
        current_user=current_user,
    )
    return await load_document_knowledge(session, doc=doc)


@router.get(
    "/documents/{document_id}/concepts",
    response_model=dict[str, list[ConceptMentionView] | list[ConceptRelationshipView]],
    summary="Fetch normalized concepts and relationships for a document",
)
async def get_document_concepts(
    document_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, list[ConceptMentionView] | list[ConceptRelationshipView]]:
    doc = await get_authorized_document_by_id(
        session,
        document_id=document_id,
        current_user=current_user,
    )
    knowledge = await load_document_knowledge(session, doc=doc)
    return {
        "concepts": knowledge.concepts,
        "relationships": knowledge.relationships,
    }


@router.get(
    "/documents/{document_id}/questions",
    response_model=list[QuestionView],
    summary="Fetch structured questions and concept mappings for a document",
)
async def get_document_questions(
    document_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[QuestionView]:
    doc = await get_authorized_document_by_id(
        session,
        document_id=document_id,
        current_user=current_user,
    )
    return await load_document_questions(session, document_id=doc.id)


@router.get(
    "/concepts/{concept_id}",
    response_model=ConceptDetailResponse,
    summary="Fetch concept details filtered to documents authorized for the caller",
)
async def get_concept_detail(
    concept_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ConceptDetailResponse:
    return await load_authorized_concept_detail(
        session,
        concept_id=concept_id,
        current_user=current_user,
    )
