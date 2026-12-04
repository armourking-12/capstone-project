"""Authorized query helpers for Milestone 4 document intelligence and concept views."""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import AccessScope
from app.models.intelligence import (
    AcademicConcept,
    AcademicDocument,
    AcademicQuestion,
    AcademicSubject,
    AcademicTopic,
    ConceptRelationship,
    DocumentConcept,
    QuestionConcept,
)
from app.schemas.auth import AuthenticatedUser
from app.schemas.intelligence import (
    ConceptDetailResponse,
    ConceptDocumentRefView,
    ConceptMentionView,
    ConceptRelationshipView,
    DocumentKnowledgeResponse,
    QuestionConceptRefView,
    QuestionView,
    TopicView,
)
from app.services.intelligence_pipeline import authorize_intelligence_source


def _is_document_visible(
    doc: AcademicDocument, *, current_user: AuthenticatedUser
) -> bool:
    if doc.access_scope == AccessScope.PUBLIC.value and doc.moderation_approved:
        return True
    return bool(doc.owner_clerk_id and doc.owner_clerk_id == current_user.clerk_user_id)


async def get_authorized_document_by_id(
    session: AsyncSession,
    *,
    document_id: str,
    current_user: AuthenticatedUser,
) -> AcademicDocument:
    doc = await session.get(AcademicDocument, document_id)
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Academic document not found.",
        )
    authorize_intelligence_source(
        current_user=current_user,
        access_scope=doc.access_scope,
        owner_clerk_id=doc.owner_clerk_id,
        moderation_approved=doc.moderation_approved,
    )
    return doc


async def get_authorized_document_by_resource_id(
    session: AsyncSession,
    *,
    mongo_resource_id: str,
    current_user: AuthenticatedUser,
) -> AcademicDocument:
    docs = (
        await session.execute(
            select(AcademicDocument)
            .where(AcademicDocument.mongo_resource_id == mongo_resource_id)
            .order_by(AcademicDocument.created_at.desc())
        )
    ).scalars().all()
    if not docs:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No indexed intelligence document found for this resource.",
        )

    for doc in docs:
        if _is_document_visible(doc, current_user=current_user):
            return doc

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You are not authorized to access intelligence for this resource.",
    )


async def load_document_knowledge(
    session: AsyncSession,
    *,
    doc: AcademicDocument,
) -> DocumentKnowledgeResponse:
    subject: AcademicSubject | None = (
        await session.get(AcademicSubject, doc.subject_id) if doc.subject_id else None
    )

    topics: list[AcademicTopic] = []
    if subject is not None:
        topics = list(
            (
                await session.execute(
                    select(AcademicTopic)
                    .where(AcademicTopic.subject_id == subject.id)
                    .order_by(AcademicTopic.name.asc())
                )
            )
            .scalars()
            .all()
        )

    concept_rows = (
        await session.execute(
            select(DocumentConcept, AcademicConcept)
            .join(AcademicConcept, AcademicConcept.id == DocumentConcept.concept_id)
            .where(DocumentConcept.document_id == doc.id)
            .order_by(DocumentConcept.page_number.asc(), AcademicConcept.name.asc())
        )
    ).all()

    concepts = [
        ConceptMentionView(
            concept_id=concept.id,
            name=concept.name,
            normalized_name=concept.normalized_name,
            concept_type=concept.concept_type,
            canonical_summary=concept.canonical_summary,
            aliases=list(concept.aliases_json or []),
            topic_id=link.topic_id or concept.topic_id,
            parent_concept_id=concept.parent_concept_id,
            mention_role=link.mention_role,
            page_number=link.page_number,
            page_numbers=list(link.page_numbers_json or []),
            evidence_text=link.evidence_text,
            confidence_score=link.confidence_score,
        )
        for link, concept in concept_rows
    ]

    rel_rows = (
        await session.execute(
            select(ConceptRelationship)
            .where(ConceptRelationship.document_id == doc.id)
            .order_by(ConceptRelationship.page_number.asc())
        )
    ).scalars().all()

    concept_ids_needed = {
        *(r.source_concept_id for r in rel_rows),
        *(r.target_concept_id for r in rel_rows),
    }
    concept_name_map: dict[str, str] = {c.concept_id: c.name for c in concepts}
    missing_ids = concept_ids_needed - set(concept_name_map.keys())
    if missing_ids:
        extra_concepts = (
            await session.execute(
                select(AcademicConcept).where(AcademicConcept.id.in_(missing_ids))
            )
        ).scalars().all()
        for ec in extra_concepts:
            concept_name_map[ec.id] = ec.name

    relationships = [
        ConceptRelationshipView(
            id=rel.id,
            source_concept_id=rel.source_concept_id,
            source_concept_name=concept_name_map.get(rel.source_concept_id, ""),
            target_concept_id=rel.target_concept_id,
            target_concept_name=concept_name_map.get(rel.target_concept_id, ""),
            relationship_type=rel.relationship_type,
            page_number=rel.page_number,
            evidence_text=rel.evidence_text,
            confidence_score=rel.confidence_score,
        )
        for rel in rel_rows
    ]

    questions = await load_document_questions(session, document_id=doc.id)

    return DocumentKnowledgeResponse(
        document_id=doc.id,
        extraction_result_id=doc.extraction_result_id,
        mongo_resource_id=doc.mongo_resource_id,
        access_scope=doc.access_scope,
        moderation_approved=doc.moderation_approved,
        document_title=doc.document_title,
        document_type=doc.document_type,
        university_name=doc.university_name,
        subject_id=subject.id if subject else None,
        subject_name=subject.name if subject else None,
        course_code=doc.course_code,
        exam_year=doc.exam_year,
        semester=doc.semester,
        summary=doc.summary,
        confidence_score=doc.confidence_score,
        topics=[
            TopicView(
                id=t.id,
                name=t.name,
                normalized_name=t.normalized_name,
                parent_topic_id=t.parent_topic_id,
                module_number=t.module_number,
                description=t.description,
                aliases=list(t.aliases_json or []),
            )
            for t in topics
        ],
        concepts=concepts,
        relationships=relationships,
        questions=questions,
    )


async def load_document_questions(
    session: AsyncSession,
    *,
    document_id: str,
) -> list[QuestionView]:
    question_rows = (
        await session.execute(
            select(AcademicQuestion)
            .where(AcademicQuestion.document_id == document_id)
            .order_by(AcademicQuestion.page_number.asc(), AcademicQuestion.created_at.asc())
        )
    ).scalars().all()
    if not question_rows:
        return []

    q_ids = [q.id for q in question_rows]
    link_rows = (
        await session.execute(
            select(QuestionConcept, AcademicConcept)
            .join(AcademicConcept, AcademicConcept.id == QuestionConcept.concept_id)
            .where(QuestionConcept.question_id.in_(q_ids))
        )
    ).all()
    links_by_q: dict[str, list[QuestionConceptRefView]] = {}
    for q_link, concept in link_rows:
        links_by_q.setdefault(q_link.question_id, []).append(
            QuestionConceptRefView(
                concept_id=concept.id,
                concept_name=concept.name,
                is_primary=q_link.is_primary,
                relevance_score=q_link.relevance_score,
                confidence_score=q_link.confidence_score,
            )
        )

    return [
        QuestionView(
            id=q.id,
            question_number=q.question_number,
            question_text=q.question_text,
            answer_text=q.answer_text,
            question_type=q.question_type,
            marks=q.marks,
            difficulty=q.difficulty,
            bloom_level=q.bloom_level,
            page_number=q.page_number,
            evidence_text=q.evidence_text,
            confidence_score=q.confidence_score,
            concepts=links_by_q.get(q.id, []),
        )
        for q in question_rows
    ]


async def load_authorized_concept_detail(
    session: AsyncSession,
    *,
    concept_id: str,
    current_user: AuthenticatedUser,
) -> ConceptDetailResponse:
    concept = await session.get(AcademicConcept, concept_id)
    if concept is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Academic concept not found.",
        )

    doc_rows = (
        await session.execute(
            select(DocumentConcept, AcademicDocument)
            .join(AcademicDocument, AcademicDocument.id == DocumentConcept.document_id)
            .where(DocumentConcept.concept_id == concept_id)
        )
    ).all()

    visible_doc_links = [
        (link, doc)
        for link, doc in doc_rows
        if _is_document_visible(doc, current_user=current_user)
    ]
    if doc_rows and not visible_doc_links:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not authorized to view documents referencing this concept.",
        )

    visible_doc_ids = {doc.id for _, doc in visible_doc_links}
    subject: AcademicSubject | None = (
        await session.get(AcademicSubject, concept.subject_id)
        if concept.subject_id
        else None
    )

    rel_rows: list[ConceptRelationship] = []
    if visible_doc_ids:
        rel_rows = list(
            (
                await session.execute(
                    select(ConceptRelationship).where(
                        ConceptRelationship.document_id.in_(visible_doc_ids),
                        (ConceptRelationship.source_concept_id == concept_id)
                        | (ConceptRelationship.target_concept_id == concept_id),
                    )
                )
            )
            .scalars()
            .all()
        )

    rel_concept_ids = {
        *(r.source_concept_id for r in rel_rows),
        *(r.target_concept_id for r in rel_rows),
        concept_id,
    }
    rel_concepts = (
        await session.execute(
            select(AcademicConcept).where(AcademicConcept.id.in_(rel_concept_ids))
        )
    ).scalars().all()
    c_name_map = {c.id: c.name for c in rel_concepts}

    relationships = [
        ConceptRelationshipView(
            id=rel.id,
            source_concept_id=rel.source_concept_id,
            source_concept_name=c_name_map.get(rel.source_concept_id, ""),
            target_concept_id=rel.target_concept_id,
            target_concept_name=c_name_map.get(rel.target_concept_id, ""),
            relationship_type=rel.relationship_type,
            page_number=rel.page_number,
            evidence_text=rel.evidence_text,
            confidence_score=rel.confidence_score,
        )
        for rel in rel_rows
    ]

    questions: list[QuestionView] = []
    if visible_doc_ids:
        q_rows = (
            await session.execute(
                select(AcademicQuestion)
                .join(QuestionConcept, QuestionConcept.question_id == AcademicQuestion.id)
                .where(
                    QuestionConcept.concept_id == concept_id,
                    AcademicQuestion.document_id.in_(visible_doc_ids),
                )
            )
        ).scalars().all()
        questions = [
            QuestionView(
                id=q.id,
                question_number=q.question_number,
                question_text=q.question_text,
                answer_text=q.answer_text,
                question_type=q.question_type,
                marks=q.marks,
                difficulty=q.difficulty,
                bloom_level=q.bloom_level,
                page_number=q.page_number,
                evidence_text=q.evidence_text,
                confidence_score=q.confidence_score,
                concepts=[],
            )
            for q in q_rows
        ]

    return ConceptDetailResponse(
        id=concept.id,
        name=concept.name,
        normalized_name=concept.normalized_name,
        concept_type=concept.concept_type,
        subject_id=subject.id if subject else None,
        subject_name=subject.name if subject else None,
        canonical_summary=concept.canonical_summary,
        aliases=list(concept.aliases_json or []),
        documents=[
            ConceptDocumentRefView(
                document_id=doc.id,
                mongo_resource_id=doc.mongo_resource_id,
                document_title=doc.document_title,
                document_type=doc.document_type,
                page_number=link.page_number,
                page_numbers=list(link.page_numbers_json or []),
                evidence_text=link.evidence_text,
                confidence_score=link.confidence_score,
            )
            for link, doc in visible_doc_links
        ],
        relationships=relationships,
        questions=questions,
    )
