"""Idempotent, constraint-safe persistence for Milestone 4 Document Intelligence."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.intelligence import (
    AcademicConcept,
    AcademicDocument,
    AcademicQuestion,
    AcademicSubject,
    AcademicTopic,
    ConceptRelationship,
    DocumentConcept,
    QuestionConcept,
    RelationshipType,
)
from app.models.job import ExtractionResult
from app.schemas.intelligence import (
    DocumentIntelligenceResult,
    ExtractedConceptItem,
    ExtractedConceptRelationshipItem,
    IntelligenceDocumentSource,
    PersistedDocumentSummary,
)
from app.services.normalization_service import (
    clean_display_name,
    compute_question_hash,
    merge_aliases,
    normalize_concept_name,
    normalize_subject_code,
    normalize_subject_name,
    normalize_topic_name,
    normalize_university_name,
)

ModelT = TypeVar("ModelT")


class IntelligencePersistenceError(Exception):
    """Base error for document intelligence persistence failures."""


class ExtractionResultNotFoundError(IntelligencePersistenceError):
    """Raised when the referenced Milestone 3 ExtractionResult does not exist."""


async def _get_or_create_with_conflict_retry(
    session: AsyncSession,
    lookup_stmt: Select[tuple[ModelT]],
    factory: Callable[[], ModelT],
) -> tuple[ModelT, bool]:
    """Fetch existing entity or insert via SAVEPOINT, recovering on unique conflicts."""
    existing = (await session.execute(lookup_stmt)).scalar_one_or_none()
    if existing is not None:
        return existing, False

    try:
        async with session.begin_nested():
            entity = factory()
            session.add(entity)
            await session.flush()
        return entity, True
    except IntegrityError:
        existing = (await session.execute(lookup_stmt)).scalar_one_or_none()
        if existing is None:
            raise
        return existing, False


def _combine_evidence(existing: str | None, incoming: str | None) -> str | None:
    cleaned_new = clean_display_name(incoming)
    cleaned_old = clean_display_name(existing)
    if not cleaned_old:
        return cleaned_new
    if not cleaned_new or cleaned_new in cleaned_old:
        return cleaned_old
    return cleaned_old


def _best_confidence(existing: float | None, incoming: float | None) -> float | None:
    if existing is None:
        return incoming
    if incoming is None:
        return existing
    return max(existing, incoming)


class IntelligencePersistenceService:
    """Persists validated DocumentIntelligenceResult idempotently without altering M3 rows."""

    async def persist_document_intelligence(
        self,
        session: AsyncSession,
        *,
        source: IntelligenceDocumentSource,
        payload: DocumentIntelligenceResult,
        commit: bool = True,
    ) -> PersistedDocumentSummary:
        """Persist intelligence graph entities idempotently inside a transaction."""
        try:
            async with session.begin_nested():
                extraction_result = await session.get(
                    ExtractionResult, source.extraction_result_id
                )
                if extraction_result is None:
                    raise ExtractionResultNotFoundError(
                        f"ExtractionResult '{source.extraction_result_id}' does not exist."
                    )

                counts: dict[str, int] = {
                    "subjects_created": 0,
                    "topics_created": 0,
                    "concepts_created": 0,
                    "concepts_reused": 0,
                    "relationships_created": 0,
                    "questions_created": 0,
                    "questions_reused": 0,
                    "question_concept_links_created": 0,
                }
                seen_concept_keys: dict[str, bool] = {}

                meta = payload.metadata
                univ_meta = meta.university_subject
                university_display = clean_display_name(univ_meta.university_name)
                norm_university = normalize_university_name(university_display)

                subject: AcademicSubject | None = None
                if univ_meta.subject_name:
                    subject, subj_created = await self._upsert_subject(
                        session,
                        subject_name=univ_meta.subject_name,
                        subject_code=univ_meta.subject_code,
                        university_name=university_display,
                        aliases=univ_meta.subject_aliases,
                        description=univ_meta.subject_description,
                    )
                    if subj_created:
                        counts["subjects_created"] += 1

                document, doc_created = await self._upsert_document(
                    session,
                    source=source,
                    payload=payload,
                    university_display=university_display,
                    norm_university=norm_university,
                    subject=subject,
                )

                topic_map: dict[str, AcademicTopic] = {}
                if subject is not None:
                    topic_map, topics_created = await self._persist_topics(
                        session,
                        subject_id=subject.id,
                        payload=payload,
                    )
                    counts["topics_created"] += topics_created

                concept_map = await self._persist_concepts_and_links(
                    session,
                    document=document,
                    subject_id=subject.id if subject is not None else None,
                    topic_map=topic_map,
                    payload=payload,
                    counts=counts,
                    seen_concept_keys=seen_concept_keys,
                )

                await self._persist_relationships(
                    session,
                    document=document,
                    subject_id=subject.id if subject is not None else None,
                    concept_map=concept_map,
                    payload=payload,
                    counts=counts,
                    seen_concept_keys=seen_concept_keys,
                )

                await self._persist_questions(
                    session,
                    document=document,
                    source=source,
                    subject_id=subject.id if subject is not None else None,
                    topic_map=topic_map,
                    concept_map=concept_map,
                    payload=payload,
                    counts=counts,
                    seen_concept_keys=seen_concept_keys,
                )

                await session.flush()

            if commit:
                await session.commit()

            return PersistedDocumentSummary(
                document_id=document.id,
                extraction_result_id=document.extraction_result_id,
                subject_id=subject.id if subject is not None else None,
                document_created=doc_created,
                subjects_created=counts["subjects_created"],
                topics_created=counts["topics_created"],
                concepts_created=counts["concepts_created"],
                concepts_reused=counts["concepts_reused"],
                relationships_created=counts["relationships_created"],
                questions_created=counts["questions_created"],
                questions_reused=counts["questions_reused"],
                question_concept_links_created=counts["question_concept_links_created"],
                created_at=document.created_at,
                updated_at=document.updated_at,
            )
        except Exception:
            await session.rollback()
            raise

    async def _upsert_subject(
        self,
        session: AsyncSession,
        *,
        subject_name: str,
        subject_code: str | None,
        university_name: str | None,
        aliases: list[str],
        description: str | None,
    ) -> tuple[AcademicSubject, bool]:
        display_name = clean_display_name(subject_name) or subject_name.strip()
        norm_name = normalize_subject_name(display_name)
        norm_univ = normalize_university_name(university_name)
        norm_code = normalize_subject_code(subject_code)

        stmt = select(AcademicSubject).where(
            AcademicSubject.normalized_university_name == norm_univ,
            AcademicSubject.normalized_name == norm_name,
        )
        subject, created = await _get_or_create_with_conflict_retry(
            session,
            stmt,
            lambda: AcademicSubject(
                name=display_name,
                normalized_name=norm_name,
                subject_code=clean_display_name(subject_code),
                normalized_subject_code=norm_code,
                university_name=clean_display_name(university_name),
                normalized_university_name=norm_univ,
                description=clean_display_name(description),
                aliases_json=merge_aliases(None, display_name, *aliases),
            ),
        )
        if not created:
            subject.aliases_json = merge_aliases(subject.aliases_json, display_name, *aliases)
            if subject.subject_code is None and subject_code:
                subject.subject_code = clean_display_name(subject_code)
                subject.normalized_subject_code = norm_code
            if subject.description is None and description:
                subject.description = clean_display_name(description)
        return subject, created

    async def _upsert_document(
        self,
        session: AsyncSession,
        *,
        source: IntelligenceDocumentSource,
        payload: DocumentIntelligenceResult,
        university_display: str | None,
        norm_university: str,
        subject: AcademicSubject | None,
    ) -> tuple[AcademicDocument, bool]:
        meta = payload.metadata
        stmt = select(AcademicDocument).where(
            AcademicDocument.extraction_result_id == source.extraction_result_id
        )
        document, created = await _get_or_create_with_conflict_retry(
            session,
            stmt,
            lambda: AcademicDocument(
                extraction_result_id=source.extraction_result_id,
                extraction_job_id=source.extraction_job_id,
                intelligence_job_id=source.intelligence_job_id,
                mongo_resource_id=source.mongo_resource_id,
                file_hash=source.file_hash,
                owner_clerk_id=source.owner_clerk_id,
                access_scope=source.access_scope,
                moderation_approved=source.moderation_approved,
                document_title=clean_display_name(meta.document_title),
                document_type=meta.document_type.value,
                university_name=university_display,
                normalized_university_name=norm_university,
                subject_id=subject.id if subject is not None else None,
                course_code=clean_display_name(meta.university_subject.subject_code),
                exam_year=meta.exam_year,
                semester=clean_display_name(meta.semester),
                summary=clean_display_name(meta.summary),
                confidence_score=meta.confidence_score,
                intelligence_model=source.intelligence_model,
                prompt_version=source.prompt_version,
                schema_version=source.schema_version,
                cache_key=source.cache_key,
                metadata_json={"warnings": payload.warnings} if payload.warnings else None,
            ),
        )
        if not created:
            if source.intelligence_job_id and document.intelligence_job_id is None:
                document.intelligence_job_id = source.intelligence_job_id
            if subject is not None and document.subject_id is None:
                document.subject_id = subject.id
            if meta.document_title and not document.document_title:
                document.document_title = clean_display_name(meta.document_title)
            if meta.summary and not document.summary:
                document.summary = clean_display_name(meta.summary)
            document.confidence_score = _best_confidence(
                document.confidence_score, meta.confidence_score
            )
            if source.cache_key and not document.cache_key:
                document.cache_key = source.cache_key
        return document, created

    async def _upsert_topic(
        self,
        session: AsyncSession,
        *,
        subject_id: str,
        name: str,
        module_number: str | None = None,
        description: str | None = None,
        aliases: list[str] | None = None,
        parent_topic_id: str | None = None,
    ) -> tuple[AcademicTopic, bool]:
        display = clean_display_name(name) or name.strip()
        norm = normalize_topic_name(display)
        stmt = select(AcademicTopic).where(
            AcademicTopic.subject_id == subject_id,
            AcademicTopic.normalized_name == norm,
        )
        topic, created = await _get_or_create_with_conflict_retry(
            session,
            stmt,
            lambda: AcademicTopic(
                subject_id=subject_id,
                parent_topic_id=parent_topic_id,
                name=display,
                normalized_name=norm,
                module_number=clean_display_name(module_number),
                description=clean_display_name(description),
                aliases_json=merge_aliases(None, display, *(aliases or [])),
            ),
        )
        if not created:
            topic.aliases_json = merge_aliases(topic.aliases_json, display, *(aliases or []))
            if parent_topic_id and parent_topic_id != topic.id and topic.parent_topic_id is None:
                topic.parent_topic_id = parent_topic_id
            if module_number and topic.module_number is None:
                topic.module_number = clean_display_name(module_number)
            if description and topic.description is None:
                topic.description = clean_display_name(description)
        return topic, created

    async def _persist_topics(
        self,
        session: AsyncSession,
        *,
        subject_id: str,
        payload: DocumentIntelligenceResult,
    ) -> tuple[dict[str, AcademicTopic], int]:
        topic_map: dict[str, AcademicTopic] = {}
        created_count = 0

        # Pass 1: ensure all referenced topic and parent names exist
        for item in payload.topics:
            if item.parent_topic_name:
                parent_norm = normalize_topic_name(item.parent_topic_name)
                if parent_norm:
                    parent, created = await self._upsert_topic(
                        session,
                        subject_id=subject_id,
                        name=item.parent_topic_name,
                    )
                    topic_map[parent_norm] = parent
                    if created:
                        created_count += 1

            item_norm = normalize_topic_name(item.name)
            if not item_norm:
                continue
            parent_id = (
                topic_map[normalize_topic_name(item.parent_topic_name)].id
                if item.parent_topic_name
                and normalize_topic_name(item.parent_topic_name) in topic_map
                else None
            )
            topic, created = await self._upsert_topic(
                session,
                subject_id=subject_id,
                name=item.name,
                module_number=item.module_number,
                description=item.description,
                aliases=item.aliases,
                parent_topic_id=parent_id,
            )
            topic_map[item_norm] = topic
            if created:
                created_count += 1

            for sub_name in item.subtopics:
                sub_norm = normalize_topic_name(sub_name)
                if not sub_norm or sub_norm == item_norm:
                    continue
                sub_topic, sub_created = await self._upsert_topic(
                    session,
                    subject_id=subject_id,
                    name=sub_name,
                    parent_topic_id=topic.id,
                )
                topic_map[sub_norm] = sub_topic
                if sub_created:
                    created_count += 1

        # Also materialize topics referenced only on concepts or questions within this subject
        extra_topic_names: list[str] = [
            *(c.topic_name for c in payload.concepts if c.topic_name),
            *(q.topic_name for q in payload.questions if q.topic_name),
        ]
        for extra_name in extra_topic_names:
            norm = normalize_topic_name(extra_name)
            if norm and norm not in topic_map:
                topic, created = await self._upsert_topic(
                    session,
                    subject_id=subject_id,
                    name=extra_name,
                )
                topic_map[norm] = topic
                if created:
                    created_count += 1

        return topic_map, created_count

    async def _upsert_concept(
        self,
        session: AsyncSession,
        *,
        subject_id: str | None,
        name: str,
        topic_id: str | None = None,
        parent_concept_id: str | None = None,
        concept_type: str = "concept",
        canonical_summary: str | None = None,
        aliases: list[str] | None = None,
        counts: dict[str, int],
        seen_concept_keys: dict[str, bool],
    ) -> AcademicConcept:
        display = clean_display_name(name) or name.strip()
        norm = normalize_concept_name(display)
        if not norm:
            raise ValueError(f"Concept name '{name}' normalizes to empty string.")

        if subject_id is None:
            stmt = select(AcademicConcept).where(
                AcademicConcept.subject_id.is_(None),
                AcademicConcept.normalized_name == norm,
            )
        else:
            stmt = select(AcademicConcept).where(
                AcademicConcept.subject_id == subject_id,
                AcademicConcept.normalized_name == norm,
            )

        concept, created = await _get_or_create_with_conflict_retry(
            session,
            stmt,
            lambda: AcademicConcept(
                subject_id=subject_id,
                topic_id=topic_id,
                parent_concept_id=parent_concept_id,
                name=display,
                normalized_name=norm,
                concept_type=concept_type,
                canonical_summary=clean_display_name(canonical_summary),
                aliases_json=merge_aliases(None, display, *(aliases or [])),
            ),
        )
        if not created:
            concept.aliases_json = merge_aliases(
                concept.aliases_json, display, *(aliases or [])
            )
            if topic_id and concept.topic_id is None:
                concept.topic_id = topic_id
            if (
                parent_concept_id
                and parent_concept_id != concept.id
                and concept.parent_concept_id is None
            ):
                concept.parent_concept_id = parent_concept_id
            if canonical_summary and concept.canonical_summary is None:
                concept.canonical_summary = clean_display_name(canonical_summary)

        if norm not in seen_concept_keys:
            seen_concept_keys[norm] = created
            if created:
                counts["concepts_created"] += 1
            else:
                counts["concepts_reused"] += 1
        return concept

    async def _upsert_document_concept(
        self,
        session: AsyncSession,
        *,
        document_id: str,
        concept_id: str,
        item: ExtractedConceptItem,
        topic_id: str | None,
    ) -> DocumentConcept:
        stmt = select(DocumentConcept).where(
            DocumentConcept.document_id == document_id,
            DocumentConcept.concept_id == concept_id,
        )
        incoming_pages = sorted(
            {
                *item.page_numbers,
                *([item.page_number] if item.page_number is not None else []),
            }
        )
        primary_page = item.page_number if item.page_number is not None else (
            incoming_pages[0] if incoming_pages else None
        )

        link, created = await _get_or_create_with_conflict_retry(
            session,
            stmt,
            lambda: DocumentConcept(
                document_id=document_id,
                concept_id=concept_id,
                topic_id=topic_id,
                mention_role=item.mention_role,
                page_number=primary_page,
                page_numbers_json=incoming_pages or None,
                evidence_text=clean_display_name(item.evidence_text),
                confidence_score=item.confidence_score,
            ),
        )
        if not created:
            merged_pages = sorted({*(link.page_numbers_json or []), *incoming_pages})
            if merged_pages:
                link.page_numbers_json = merged_pages
                if link.page_number is None:
                    link.page_number = merged_pages[0]
            if link.topic_id is None and topic_id is not None:
                link.topic_id = topic_id
            link.evidence_text = _combine_evidence(link.evidence_text, item.evidence_text)
            link.confidence_score = _best_confidence(link.confidence_score, item.confidence_score)
        return link

    async def _persist_concepts_and_links(
        self,
        session: AsyncSession,
        *,
        document: AcademicDocument,
        subject_id: str | None,
        topic_map: dict[str, AcademicTopic],
        payload: DocumentIntelligenceResult,
        counts: dict[str, int],
        seen_concept_keys: dict[str, bool],
    ) -> dict[str, AcademicConcept]:
        concept_map: dict[str, AcademicConcept] = {}

        for item in payload.concepts:
            topic_id = (
                topic_map[normalize_topic_name(item.topic_name)].id
                if item.topic_name and normalize_topic_name(item.topic_name) in topic_map
                else None
            )

            parent_id: str | None = None
            if item.parent_concept_name:
                parent_norm = normalize_concept_name(item.parent_concept_name)
                if parent_norm and parent_norm != normalize_concept_name(item.name):
                    parent_concept = await self._upsert_concept(
                        session,
                        subject_id=subject_id,
                        name=item.parent_concept_name,
                        topic_id=topic_id,
                        counts=counts,
                        seen_concept_keys=seen_concept_keys,
                    )
                    concept_map[parent_norm] = parent_concept
                    parent_id = parent_concept.id

            concept = await self._upsert_concept(
                session,
                subject_id=subject_id,
                name=item.name,
                topic_id=topic_id,
                parent_concept_id=parent_id,
                concept_type=item.concept_type,
                canonical_summary=item.canonical_summary,
                aliases=item.aliases,
                counts=counts,
                seen_concept_keys=seen_concept_keys,
            )
            concept_norm = concept.normalized_name
            concept_map[concept_norm] = concept

            await self._upsert_document_concept(
                session,
                document_id=document.id,
                concept_id=concept.id,
                item=item,
                topic_id=topic_id,
            )

            for sub_name in item.sub_concepts:
                sub_norm = normalize_concept_name(sub_name)
                if not sub_norm or sub_norm == concept_norm:
                    continue
                sub_concept = await self._upsert_concept(
                    session,
                    subject_id=subject_id,
                    name=sub_name,
                    topic_id=topic_id,
                    parent_concept_id=concept.id,
                    counts=counts,
                    seen_concept_keys=seen_concept_keys,
                )
                concept_map[sub_norm] = sub_concept
                sub_item = ExtractedConceptItem(
                    name=sub_name,
                    topic_name=item.topic_name,
                    parent_concept_name=item.name,
                    mention_role="supporting",
                    page_number=item.page_number,
                    page_numbers=item.page_numbers,
                    evidence_text=item.evidence_text,
                    confidence_score=item.confidence_score,
                )
                await self._upsert_document_concept(
                    session,
                    document_id=document.id,
                    concept_id=sub_concept.id,
                    item=sub_item,
                    topic_id=topic_id,
                )

        return concept_map

    async def _persist_relationships(
        self,
        session: AsyncSession,
        *,
        document: AcademicDocument,
        subject_id: str | None,
        concept_map: dict[str, AcademicConcept],
        payload: DocumentIntelligenceResult,
        counts: dict[str, int],
        seen_concept_keys: dict[str, bool],
    ) -> None:
        all_edges: list[ExtractedConceptRelationshipItem] = [
            *payload.concept_relationships,
            *(item.to_relationship_item() for item in payload.prerequisite_relationships),
        ]

        for edge in all_edges:
            if (
                edge.relationship_type == RelationshipType.PREREQUISITE_OF
                and not clean_display_name(edge.evidence_text)
            ):
                raise ValueError(
                    "Prerequisite relationships require non-empty evidence_text."
                )

            src_norm = normalize_concept_name(edge.source_concept_name)
            tgt_norm = normalize_concept_name(edge.target_concept_name)
            if not src_norm or not tgt_norm or src_norm == tgt_norm:
                continue

            src = concept_map.get(src_norm)
            if src is None:
                src = await self._upsert_concept(
                    session,
                    subject_id=subject_id,
                    name=edge.source_concept_name,
                    counts=counts,
                    seen_concept_keys=seen_concept_keys,
                )
                concept_map[src_norm] = src

            tgt = concept_map.get(tgt_norm)
            if tgt is None:
                tgt = await self._upsert_concept(
                    session,
                    subject_id=subject_id,
                    name=edge.target_concept_name,
                    counts=counts,
                    seen_concept_keys=seen_concept_keys,
                )
                concept_map[tgt_norm] = tgt

            if src.id == tgt.id:
                continue

            stmt = select(ConceptRelationship).where(
                ConceptRelationship.document_id == document.id,
                ConceptRelationship.source_concept_id == src.id,
                ConceptRelationship.target_concept_id == tgt.id,
                ConceptRelationship.relationship_type == edge.relationship_type.value,
            )
            rel, created = await _get_or_create_with_conflict_retry(
                session,
                stmt,
                lambda: ConceptRelationship(
                    document_id=document.id,
                    source_concept_id=src.id,
                    target_concept_id=tgt.id,
                    relationship_type=edge.relationship_type.value,
                    page_number=edge.page_number,
                    evidence_text=clean_display_name(edge.evidence_text),
                    confidence_score=edge.confidence_score,
                ),
            )
            if created:
                counts["relationships_created"] += 1
            else:
                rel.evidence_text = _combine_evidence(rel.evidence_text, edge.evidence_text)
                rel.confidence_score = _best_confidence(
                    rel.confidence_score, edge.confidence_score
                )
                if rel.page_number is None and edge.page_number is not None:
                    rel.page_number = edge.page_number

    async def _persist_questions(
        self,
        session: AsyncSession,
        *,
        document: AcademicDocument,
        source: IntelligenceDocumentSource,
        subject_id: str | None,
        topic_map: dict[str, AcademicTopic],
        concept_map: dict[str, AcademicConcept],
        payload: DocumentIntelligenceResult,
        counts: dict[str, int],
        seen_concept_keys: dict[str, bool],
    ) -> None:
        seen_q_hashes: set[str] = set()

        for q_item in payload.questions:
            q_hash = compute_question_hash(q_item.question_text)
            topic_id = (
                topic_map[normalize_topic_name(q_item.topic_name)].id
                if q_item.topic_name and normalize_topic_name(q_item.topic_name) in topic_map
                else None
            )
            stmt = select(AcademicQuestion).where(
                AcademicQuestion.document_id == document.id,
                AcademicQuestion.normalized_question_hash == q_hash,
            )
            question, created = await _get_or_create_with_conflict_retry(
                session,
                stmt,
                lambda: AcademicQuestion(
                    document_id=document.id,
                    extraction_result_id=source.extraction_result_id,
                    subject_id=subject_id,
                    topic_id=topic_id,
                    question_number=clean_display_name(q_item.question_number),
                    question_text=clean_display_name(q_item.question_text) or q_item.question_text,
                    normalized_question_hash=q_hash,
                    answer_text=clean_display_name(q_item.answer_text),
                    question_type=q_item.question_type,
                    marks=q_item.marks,
                    difficulty=q_item.difficulty,
                    bloom_level=q_item.bloom_level,
                    page_number=q_item.page_number,
                    evidence_text=clean_display_name(q_item.evidence_text),
                    confidence_score=q_item.confidence_score,
                ),
            )
            if q_hash not in seen_q_hashes:
                seen_q_hashes.add(q_hash)
                if created:
                    counts["questions_created"] += 1
                else:
                    counts["questions_reused"] += 1

            if not created:
                if question.answer_text is None and q_item.answer_text:
                    question.answer_text = clean_display_name(q_item.answer_text)
                if question.topic_id is None and topic_id is not None:
                    question.topic_id = topic_id
                if question.page_number is None and q_item.page_number is not None:
                    question.page_number = q_item.page_number
                question.evidence_text = _combine_evidence(
                    question.evidence_text, q_item.evidence_text
                )
                question.confidence_score = _best_confidence(
                    question.confidence_score, q_item.confidence_score
                )

            for mapping in q_item.concepts:
                c_norm = normalize_concept_name(mapping.concept_name)
                if not c_norm:
                    continue
                concept = concept_map.get(c_norm)
                if concept is None:
                    concept = await self._upsert_concept(
                        session,
                        subject_id=subject_id,
                        name=mapping.concept_name,
                        topic_id=topic_id,
                        counts=counts,
                        seen_concept_keys=seen_concept_keys,
                    )
                    concept_map[c_norm] = concept

                link_stmt = select(QuestionConcept).where(
                    QuestionConcept.question_id == question.id,
                    QuestionConcept.concept_id == concept.id,
                )
                q_link, link_created = await _get_or_create_with_conflict_retry(
                    session,
                    link_stmt,
                    lambda: QuestionConcept(
                        question_id=question.id,
                        concept_id=concept.id,
                        is_primary=mapping.is_primary,
                        relevance_score=mapping.relevance_score,
                        confidence_score=mapping.confidence_score,
                        page_number=mapping.page_number or q_item.page_number,
                        evidence_text=clean_display_name(
                            mapping.evidence_text or q_item.evidence_text
                        ),
                    ),
                )
                if link_created:
                    counts["question_concept_links_created"] += 1
                else:
                    q_link.confidence_score = _best_confidence(
                        q_link.confidence_score, mapping.confidence_score
                    )
                    q_link.relevance_score = _best_confidence(
                        q_link.relevance_score, mapping.relevance_score
                    )
                    q_link.evidence_text = _combine_evidence(
                        q_link.evidence_text, mapping.evidence_text
                    )
