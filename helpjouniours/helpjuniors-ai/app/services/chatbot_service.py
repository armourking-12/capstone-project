"""Grounded Study AI chatbot service powered by Milestone 4 intelligence & Gemini."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from fastapi import HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import AccessScope
from app.core.config import Settings
from app.models.intelligence import (
    AcademicConcept,
    AcademicDocument,
    AcademicQuestion,
    AcademicSubject,
    DocumentConcept,
)
from app.models.job import ExtractionJob, ExtractionResult
from app.schemas.auth import AuthenticatedUser
from app.schemas.intelligence import (
    ChatCitation,
    ChatConceptRef,
    ChatQuestionRef,
    ChatRequest,
    ChatResponse,
)
from app.services.cache_service import (
    CHAT_CACHE_NAMESPACE,
    NamespacedJsonCacheService,
    build_version_tag,
    compute_chat_cache_key,
)
from app.services.gemini_service import (
    GeminiConfigurationError,
    GeminiDisabledError,
    GeminiExtractionError,
    OfficialGenAITransport,
    execute_with_gemini_retries,
    extract_usage_tokens,
    parse_validated_model,
)
from app.services.intelligence_gemini_service import IntelligenceTextTransport
from app.services.intelligence_query_service import (
    get_authorized_document_by_id,
    get_authorized_document_by_resource_id,
    load_document_knowledge,
)
from app.services.normalization_service import normalize_concept_name, normalize_question_text
from app.services.usage_service import (
    BudgetReservation,
    QuotaBudgetExhaustedError,
    UsageBudgetService,
)

CHAT_SYSTEM_INSTRUCTION = (
    "You are HelpJuniors Study AI, an academic assistant helping college students understand "
    "Previous Year Question Papers (PYQs), study notes, assignments, and exam concepts.\n"
    "RULES:\n"
    "1. Ground your answer in the provided HelpJuniors document intelligence, extracted concepts, "
    "relationships, practice/exam questions, and evidence snippets whenever present.\n"
    "2. When citing facts from the provided context, reference only the real document titles and "
    "page numbers given in the context. Never invent page numbers, citations, or fake exam marks.\n"
    "3. You may provide clear step-by-step academic explanations and study guidance, clearly "
    "indicating what comes from the uploaded study material versus general academic explanation.\n"
    "4. Return valid JSON matching the schema with a clear markdown `answer` and only the "
    "zero-based `cited_source_indices` you actually relied on."
)

_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "can",
    "define",
    "describe",
    "difference",
    "do",
    "does",
    "explain",
    "for",
    "from",
    "give",
    "help",
    "how",
    "in",
    "is",
    "it",
    "me",
    "notes",
    "of",
    "on",
    "or",
    "paper",
    "please",
    "question",
    "questions",
    "show",
    "summarize",
    "summary",
    "tell",
    "that",
    "the",
    "this",
    "to",
    "understand",
    "what",
    "when",
    "where",
    "which",
    "why",
    "with",
}


class _ChatLLMOutput(BaseModel):
    answer: str = Field(min_length=1)
    cited_source_indices: list[int] = Field(default_factory=list)


def _extract_search_terms(message: str, subject_filter: str | None) -> list[str]:
    normalized = normalize_concept_name(message)
    tokens = [
        tok
        for tok in re.split(r"\s+", normalized)
        if len(tok) >= 2 and tok not in _STOPWORDS
    ]
    if subject_filter:
        tokens.extend(
            tok
            for tok in re.split(r"\s+", normalize_concept_name(subject_filter))
            if len(tok) >= 2 and tok not in _STOPWORDS
        )
    deduped: list[str] = []
    for tok in tokens:
        if tok not in deduped:
            deduped.append(tok)
    return deduped[:8]


class StudyChatService:
    """Grounded academic chatbot reusing Milestone 4 normalized knowledge and cost controls."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: IntelligenceTextTransport | None = None,
        cache_service: NamespacedJsonCacheService | None = None,
        usage_service: UsageBudgetService | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport or OfficialGenAITransport()
        self._cache = cache_service or NamespacedJsonCacheService(CHAT_CACHE_NAMESPACE)
        self._usage = usage_service or UsageBudgetService()

    def _ensure_ready(self) -> None:
        if not self._settings.gemini_enabled:
            raise GeminiDisabledError()
        if not self._settings.gemini_api_key.strip():
            raise GeminiConfigurationError()

    async def answer_question(
        self,
        session: AsyncSession,
        *,
        current_user: AuthenticatedUser,
        request: ChatRequest,
    ) -> ChatResponse:
        candidate_citations: list[ChatCitation] = []
        related_concepts: list[ChatConceptRef] = []
        practice_questions: list[ChatQuestionRef] = []
        context_blocks: list[dict[str, Any]] = []
        document_indexed = False

        # 1. Target document mode (strictly authorized)
        if request.document_id or request.mongo_resource_id:
            target_doc: AcademicDocument | None = None
            try:
                if request.document_id:
                    target_doc = await get_authorized_document_by_id(
                        session,
                        document_id=request.document_id,
                        current_user=current_user,
                    )
                elif request.mongo_resource_id:
                    target_doc = await get_authorized_document_by_resource_id(
                        session,
                        mongo_resource_id=request.mongo_resource_id,
                        current_user=current_user,
                    )
            except HTTPException as exc:
                if exc.status_code != status.HTTP_404_NOT_FOUND:
                    raise

            if target_doc is not None:
                document_indexed = True
                knowledge = await load_document_knowledge(session, doc=target_doc)
                ext_result = await session.get(
                    ExtractionResult, target_doc.extraction_result_id
                )

                for c in knowledge.concepts[:20]:
                    related_concepts.append(
                        ChatConceptRef(
                            concept_id=c.concept_id,
                            name=c.name,
                            concept_type=c.concept_type,
                            subject_name=knowledge.subject_name,
                        )
                    )
                    if len(candidate_citations) < 12:
                        candidate_citations.append(
                            ChatCitation(
                                document_id=knowledge.document_id,
                                mongo_resource_id=knowledge.mongo_resource_id,
                                document_title=knowledge.document_title,
                                subject_name=knowledge.subject_name,
                                page_number=c.page_number,
                                evidence_text=c.evidence_text or c.canonical_summary,
                                match_type="document_intelligence",
                            )
                        )

                for q in knowledge.questions[:10]:
                    practice_questions.append(
                        ChatQuestionRef(
                            question_id=q.id,
                            question_number=q.question_number,
                            question_text=q.question_text,
                            marks=q.marks,
                            page_number=q.page_number,
                        )
                    )
                    if len(candidate_citations) < 15:
                        candidate_citations.append(
                            ChatCitation(
                                document_id=knowledge.document_id,
                                mongo_resource_id=knowledge.mongo_resource_id,
                                document_title=knowledge.document_title,
                                subject_name=knowledge.subject_name,
                                page_number=q.page_number,
                                evidence_text=q.evidence_text or q.question_text[:200],
                                match_type="document_intelligence",
                            )
                        )

                if not candidate_citations:
                    candidate_citations.append(
                        ChatCitation(
                            document_id=knowledge.document_id,
                            mongo_resource_id=knowledge.mongo_resource_id,
                            document_title=knowledge.document_title,
                            subject_name=knowledge.subject_name,
                            page_number=1,
                            evidence_text=knowledge.summary,
                            match_type="document_intelligence",
                        )
                    )

                context_blocks.append(
                    {
                        "mode": "target_document",
                        "document_title": knowledge.document_title,
                        "document_type": knowledge.document_type,
                        "university": knowledge.university_name,
                        "subject": knowledge.subject_name,
                        "course_code": knowledge.course_code,
                        "exam_year": knowledge.exam_year,
                        "semester": knowledge.semester,
                        "summary": knowledge.summary,
                        "topics": [t.name for t in knowledge.topics[:15]],
                        "concepts": [
                            {
                                "name": c.name,
                                "type": c.concept_type,
                                "summary": c.canonical_summary,
                                "page": c.page_number,
                                "evidence": c.evidence_text,
                            }
                            for c in knowledge.concepts[:20]
                        ],
                        "relationships": [
                            {
                                "source": r.source_concept_name,
                                "type": r.relationship_type,
                                "target": r.target_concept_name,
                                "page": r.page_number,
                                "evidence": r.evidence_text,
                            }
                            for r in knowledge.relationships[:15]
                        ],
                        "questions": [
                            {
                                "number": q.question_number,
                                "text": q.question_text,
                                "answer": q.answer_text,
                                "marks": q.marks,
                                "page": q.page_number,
                            }
                            for q in knowledge.questions[:12]
                        ],
                        "raw_extraction_excerpt": (
                            {
                                "definitions": (ext_result.result_json or {}).get(
                                    "important_definitions", []
                                )[:8],
                                "equations": (ext_result.result_json or {}).get(
                                    "mathematical_equations", []
                                )[:6],
                            }
                            if ext_result
                            else None
                        ),
                    }
                )
            elif request.mongo_resource_id:
                # Check if an authorized M3 ExtractionJob/Result exists even before M4
                m3_job = (
                    await session.execute(
                        select(ExtractionJob)
                        .where(
                            ExtractionJob.job_type == "extraction",
                            ExtractionJob.mongo_resource_id == request.mongo_resource_id,
                            ExtractionJob.extraction_result_id.is_not(None),
                        )
                        .order_by(ExtractionJob.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if m3_job is not None:
                    is_visible = (
                        m3_job.access_scope == AccessScope.PUBLIC.value
                        and m3_job.moderation_approved
                    ) or (m3_job.owner_clerk_id == current_user.clerk_user_id)
                    if not is_visible:
                        raise HTTPException(
                            status_code=status.HTTP_403_FORBIDDEN,
                            detail="You are not authorized to chat about this resource.",
                        )
                    ext_result = (
                        await session.get(ExtractionResult, m3_job.extraction_result_id)
                        if m3_job.extraction_result_id
                        else None
                    )
                    if ext_result is not None:
                        context_blocks.append(
                            {
                                "mode": "extraction_result_fallback",
                                "document_title": m3_job.document_title,
                                "extracted": ext_result.result_json,
                            }
                        )
                        candidate_citations.append(
                            ChatCitation(
                                mongo_resource_id=m3_job.mongo_resource_id,
                                document_title=m3_job.document_title,
                                page_number=1,
                                evidence_text="Extracted document content",
                                match_type="extraction_result",
                            )
                        )
        else:
            # 2. Global HelpJuniors platform retrieval across authorized M4 knowledge tables
            terms = _extract_search_terms(request.message, request.subject_filter)
            visibility_filter = or_(
                (AcademicDocument.access_scope == AccessScope.PUBLIC.value)
                & (AcademicDocument.moderation_approved.is_(True)),
                AcademicDocument.owner_clerk_id == current_user.clerk_user_id,
            )
            visible_docs = (
                await session.execute(
                    select(AcademicDocument, AcademicSubject)
                    .outerjoin(
                        AcademicSubject, AcademicSubject.id == AcademicDocument.subject_id
                    )
                    .where(visibility_filter)
                    .order_by(AcademicDocument.created_at.desc())
                    .limit(40)
                )
            ).all()

            visible_doc_map: dict[str, tuple[AcademicDocument, AcademicSubject | None]] = {
                doc.id: (doc, subj) for doc, subj in visible_docs
            }

            if visible_doc_map and terms:
                doc_ids = list(visible_doc_map.keys())
                concept_filters = [
                    AcademicConcept.normalized_name.contains(term) for term in terms
                ]
                concept_matches = (
                    await session.execute(
                        select(DocumentConcept, AcademicConcept, AcademicDocument)
                        .join(
                            AcademicConcept,
                            AcademicConcept.id == DocumentConcept.concept_id,
                        )
                        .join(
                            AcademicDocument,
                            AcademicDocument.id == DocumentConcept.document_id,
                        )
                        .where(
                            DocumentConcept.document_id.in_(doc_ids),
                            or_(*concept_filters),
                        )
                        .limit(12)
                    )
                ).all()

                seen_concept_ids: set[str] = set()
                matched_concepts_context: list[dict[str, Any]] = []
                for link, concept, doc in concept_matches:
                    _, subj = visible_doc_map[doc.id]
                    if concept.id not in seen_concept_ids:
                        seen_concept_ids.add(concept.id)
                        related_concepts.append(
                            ChatConceptRef(
                                concept_id=concept.id,
                                name=concept.name,
                                concept_type=concept.concept_type,
                                subject_name=subj.name if subj else None,
                            )
                        )
                    idx = len(candidate_citations)
                    candidate_citations.append(
                        ChatCitation(
                            document_id=doc.id,
                            mongo_resource_id=doc.mongo_resource_id,
                            document_title=doc.document_title,
                            subject_name=subj.name if subj else None,
                            page_number=link.page_number,
                            evidence_text=link.evidence_text or concept.canonical_summary,
                            match_type="document_intelligence",
                        )
                    )
                    matched_concepts_context.append(
                        {
                            "source_index": idx,
                            "document_title": doc.document_title,
                            "subject": subj.name if subj else None,
                            "concept": concept.name,
                            "summary": concept.canonical_summary,
                            "page": link.page_number,
                            "evidence": link.evidence_text,
                        }
                    )

                q_filters = [AcademicQuestion.question_text.ilike(f"%{term}%") for term in terms]
                q_matches = (
                    await session.execute(
                        select(AcademicQuestion, AcademicDocument)
                        .join(
                            AcademicDocument,
                            AcademicDocument.id == AcademicQuestion.document_id,
                        )
                        .where(
                            AcademicQuestion.document_id.in_(doc_ids),
                            or_(*q_filters),
                        )
                        .limit(8)
                    )
                ).all()
                matched_questions_context: list[dict[str, Any]] = []
                for q, doc in q_matches:
                    _, subj = visible_doc_map[doc.id]
                    practice_questions.append(
                        ChatQuestionRef(
                            question_id=q.id,
                            question_number=q.question_number,
                            question_text=q.question_text,
                            marks=q.marks,
                            page_number=q.page_number,
                        )
                    )
                    idx = len(candidate_citations)
                    candidate_citations.append(
                        ChatCitation(
                            document_id=doc.id,
                            mongo_resource_id=doc.mongo_resource_id,
                            document_title=doc.document_title,
                            subject_name=subj.name if subj else None,
                            page_number=q.page_number,
                            evidence_text=q.evidence_text or q.question_text[:200],
                            match_type="document_intelligence",
                        )
                    )
                    matched_questions_context.append(
                        {
                            "source_index": idx,
                            "document_title": doc.document_title,
                            "question": q.question_text,
                            "answer": q.answer_text,
                            "marks": q.marks,
                            "page": q.page_number,
                        }
                    )

                if matched_concepts_context or matched_questions_context:
                    document_indexed = True
                    context_blocks.append(
                        {
                            "mode": "platform_knowledge_search",
                            "matched_concepts": matched_concepts_context,
                            "matched_questions": matched_questions_context,
                        }
                    )

        # Include sanitized approved MongoDB resources + full saved aiMetadata forwarded by BFF
        if request.catalog_hints:
            seen_question_texts = {
                normalize_question_text(q.question_text) for q in practice_questions
            }
            seen_concept_names = {
                normalize_concept_name(c.name) for c in related_concepts
            }
            catalog_items: list[dict[str, Any]] = []

            for hint in request.catalog_hints[:6]:
                has_rich_meta = bool(
                    hint.summary
                    or hint.topics
                    or hint.concepts
                    or hint.definitions
                    or hint.equations
                    or hint.questions
                )
                if has_rich_meta:
                    document_indexed = True

                hint_match_type = (
                    "extraction_result" if has_rich_meta else "catalog_match"
                )
                summary_idx = len(candidate_citations)
                candidate_citations.append(
                    ChatCitation(
                        mongo_resource_id=hint.mongo_resource_id,
                        document_title=hint.title,
                        subject_name=hint.subject,
                        page_number=1 if has_rich_meta else None,
                        evidence_text=(
                            hint.summary[:240]
                            if hint.summary
                            else hint.description[:240]
                            if hint.description
                            else f"{hint.resource_type or 'Resource'} | {hint.university or 'HelpJuniors'}"
                        ),
                        match_type=hint_match_type,
                    )
                )

                for cname in hint.concepts[:12]:
                    cnorm = normalize_concept_name(cname)
                    if cnorm and cnorm not in seen_concept_names and len(related_concepts) < 12:
                        seen_concept_names.add(cnorm)
                        related_concepts.append(
                            ChatConceptRef(
                                concept_id=f"mongo:{hint.mongo_resource_id}:{cnorm[:24]}",
                                name=cname,
                                concept_type="concept",
                                subject_name=hint.subject,
                            )
                        )

                for q_idx, q in enumerate(hint.questions[:12]):
                    qnorm = normalize_question_text(q.question_text)
                    parsed_marks: float | None = None
                    if q.marks:
                        m = re.search(r"[\d.]+", q.marks)
                        if m:
                            try:
                                parsed_marks = float(m.group(0))
                            except ValueError:
                                parsed_marks = None
                    if qnorm and qnorm not in seen_question_texts and len(practice_questions) < 10:
                        seen_question_texts.add(qnorm)
                        practice_questions.append(
                            ChatQuestionRef(
                                question_id=f"mongo:{hint.mongo_resource_id}:q{q_idx}",
                                question_number=q.question_number,
                                question_text=q.question_text,
                                marks=parsed_marks,
                                page_number=q.page_number,
                            )
                        )
                    if len(candidate_citations) < 20:
                        candidate_citations.append(
                            ChatCitation(
                                mongo_resource_id=hint.mongo_resource_id,
                                document_title=hint.title,
                                subject_name=hint.subject,
                                page_number=q.page_number,
                                evidence_text=q.question_text[:220],
                                match_type="extraction_result",
                            )
                        )

                catalog_items.append(
                    {
                        "source_index": summary_idx,
                        "title": hint.title,
                        "subject": hint.subject,
                        "subject_code": hint.subject_code,
                        "university": hint.university,
                        "course": hint.course,
                        "type": hint.resource_type,
                        "exam_type": hint.exam_type,
                        "semester": hint.semester,
                        "year": hint.year,
                        "description": hint.description,
                        "tags": hint.tags,
                        "summary": hint.summary,
                        "topics": hint.topics[:20],
                        "subtopics": hint.subtopics[:20],
                        "concepts": hint.concepts[:25],
                        "definitions": [d.model_dump() for d in hint.definitions[:15]],
                        "equations": [eq.model_dump() for eq in hint.equations[:10]],
                        "questions": [q.model_dump() for q in hint.questions[:25]],
                    }
                )
            context_blocks.append(
                {
                    "mode": "mongodb_resource_intelligence",
                    "resources": catalog_items,
                }
            )

        indexed_citations = [
            {"source_index": idx, **cit.model_dump()}
            for idx, cit in enumerate(candidate_citations)
        ]

        # Single-turn deterministic cache lookup (only when no multi-turn history)
        cache_eligible = len(request.history) == 0
        context_fingerprint = hashlib.sha256(
            json.dumps(context_blocks, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        scope_key = (
            f"doc:{request.document_id}"
            if request.document_id
            else (
                f"res:{request.mongo_resource_id}"
                if request.mongo_resource_id
                else f"global:{current_user.clerk_user_id if context_blocks else 'public'}"
            )
        )
        cache_key = compute_chat_cache_key(
            normalized_query=normalize_question_text(request.message),
            scope_key=scope_key,
            context_fingerprint=context_fingerprint,
            gemini_model=self._settings.gemini_model,
            prompt_version=self._settings.gemini_chat_prompt_version,
        )
        version_tag = build_version_tag(
            gemini_model=self._settings.gemini_model,
            prompt_version=self._settings.gemini_chat_prompt_version,
            schema_version="chat-v1",
        )

        if cache_eligible:
            cached = await self._cache.get_cached_payload(
                session, cache_key=cache_key, version_tag=version_tag
            )
            if cached is not None:
                await self._usage.record_cache_hit(
                    session,
                    provider="gemini",
                    model_name=self._settings.gemini_model,
                )
                await session.commit()
                return ChatResponse(
                    answer=cached["answer"],
                    citations=[ChatCitation.model_validate(c) for c in cached.get("citations", [])],
                    related_concepts=related_concepts[:8],
                    practice_questions=practice_questions[:6],
                    grounded_document_count=len(
                        {c.mongo_resource_id for c in candidate_citations}
                    ),
                    document_indexed=document_indexed,
                    cache_hit=True,
                    model_name=self._settings.gemini_model,
                )

        # Enforce Gemini config & daily/monthly budget before inference
        try:
            self._ensure_ready()
            await self._usage.assert_within_budget(
                session,
                settings=self._settings,
                model_name=self._settings.gemini_model,
                provider="gemini",
            )
        except GeminiExtractionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        except QuotaBudgetExhaustedError as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)
            ) from exc

        prompt_payload = {
            "student_question": request.message,
            "recent_conversation": [h.model_dump() for h in request.history[-6:]],
            "available_sources": indexed_citations,
            "grounded_knowledge": context_blocks,
        }
        prompt_text = (
            "Answer the student's question accurately and helpfully using the provided "
            "HelpJuniors knowledge context.\n\n"
            f"{json.dumps(prompt_payload, ensure_ascii=False)}"
        )

        reservation: BudgetReservation | None = None
        try:
            reservation = await self._usage.reserve_request_slot(
                session,
                settings=self._settings,
                model_name=self._settings.gemini_model,
                provider="gemini",
            )

            raw_response, _ = await execute_with_gemini_retries(
                self._settings,
                self._transport.generate_structured_from_text,
                api_key=self._settings.gemini_api_key,
                model=self._settings.gemini_model,
                system_instruction=CHAT_SYSTEM_INSTRUCTION,
                prompt=prompt_text,
                response_schema=_ChatLLMOutput,
                max_output_tokens=self._settings.gemini_chat_max_output_tokens,
                temperature=0.2,
            )
            parsed = parse_validated_model(raw_response, _ChatLLMOutput)
            in_tok, out_tok, _ = extract_usage_tokens(raw_response)

            await self._usage.reconcile_reservation(
                session,
                reservation=reservation,
                settings=self._settings,
                success=True,
                input_tokens=in_tok,
                output_tokens=out_tok,
                pages_processed=0,
                cache_miss=True,
            )
            reservation = None

            selected_citations: list[ChatCitation] = []
            seen_cit_keys: set[tuple[str, int | None, str | None]] = set()
            for idx in parsed.cited_source_indices:
                if 0 <= idx < len(candidate_citations):
                    cit = candidate_citations[idx]
                    key = (cit.mongo_resource_id, cit.page_number, cit.evidence_text)
                    if key not in seen_cit_keys:
                        seen_cit_keys.add(key)
                        selected_citations.append(cit)
            if not selected_citations and candidate_citations:
                selected_citations = candidate_citations[:3]

            if cache_eligible:
                await self._cache.store_payload(
                    session,
                    cache_key=cache_key,
                    version_tag=version_tag,
                    payload_json={
                        "answer": parsed.answer,
                        "citations": [c.model_dump(mode="json") for c in selected_citations],
                    },
                    ttl_days=self._settings.chat_cache_ttl_days,
                )

            await session.commit()
            return ChatResponse(
                answer=parsed.answer,
                citations=selected_citations,
                related_concepts=related_concepts[:8],
                practice_questions=practice_questions[:6],
                grounded_document_count=len(
                    {c.mongo_resource_id for c in candidate_citations}
                ),
                document_indexed=document_indexed,
                cache_hit=False,
                model_name=self._settings.gemini_model,
                input_tokens=in_tok,
                output_tokens=out_tok,
            )
        except QuotaBudgetExhaustedError as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)
            ) from exc
        except GeminiExtractionError as exc:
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
                await session.commit()
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        except Exception as exc:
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
                await session.commit()
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Unexpected error while generating study chat response.",
            ) from exc
