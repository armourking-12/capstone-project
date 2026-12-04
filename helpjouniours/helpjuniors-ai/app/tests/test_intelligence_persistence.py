"""Tests for Milestone 4 idempotent persistence, rollback, concurrency, and worker isolation."""

from __future__ import annotations

import asyncio
import copy
import hashlib
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.database.base import Base
from app.database.connection import db_manager
from app.models.intelligence import (
    AcademicConcept,
    AcademicDocument,
    AcademicDocumentType,
    AcademicQuestion,
    AcademicSubject,
    AcademicTopic,
    ConceptRelationship,
    DocumentConcept,
    QuestionConcept,
    RelationshipType,
)
from app.models.job import ExtractionJob, ExtractionResult, JobStatus
from app.schemas.intelligence import (
    DocumentIntelligenceMetadata,
    DocumentIntelligenceResult,
    ExtractedConceptItem,
    ExtractedConceptRelationshipItem,
    ExtractedQuestionItem,
    ExtractedTopicItem,
    IntelligenceDocumentSource,
    PrerequisiteRelationshipItem,
    QuestionConceptMappingItem,
    UniversitySubjectMetadata,
)
from app.services.intelligence_persistence import (
    ExtractionResultNotFoundError,
    IntelligencePersistenceService,
    _get_or_create_with_conflict_retry,
)
from app.workers.extraction_worker import ExtractionWorker


def _make_extraction_result(suffix: str) -> ExtractionResult:
    file_hash = hashlib.sha256(f"file-{suffix}".encode()).hexdigest()
    cache_key = hashlib.sha256(f"cache-{suffix}".encode()).hexdigest()
    return ExtractionResult(
        file_hash=file_hash,
        cache_key=cache_key,
        gemini_model="gemini-2.5-flash",
        prompt_version="m3-v1",
        schema_version="m3-v1",
        mime_type="application/pdf",
        file_size_bytes=4096,
        page_count=5,
        result_json={
            "document_title": f"Original M3 Title {suffix}",
            "important_definitions": [{"term": "Deadlock", "definition": "Blocked cycle"}],
        },
        warnings_json=[{"code": "NONE", "message": "ok"}],
    )


def _sample_intelligence_payload(
    *,
    subject_name: str = "Operating Systems",
    university_name: str = "University of Mumbai",
    concept_name: str = "Banker's Algorithm",
    aliases: list[str] | None = None,
) -> DocumentIntelligenceResult:
    return DocumentIntelligenceResult(
        metadata=DocumentIntelligenceMetadata(
            document_title="OS Exam Paper",
            document_type=AcademicDocumentType.PYQ,
            university_subject=UniversitySubjectMetadata(
                university_name=university_name,
                subject_name=subject_name,
                subject_code="CSC 502",
                subject_aliases=["OS"],
            ),
            exam_year=2024,
            semester="Sem 5",
            summary="Covers deadlocks and scheduling.",
            confidence_score=0.93,
        ),
        topics=[
            ExtractedTopicItem(
                name="Deadlocks",
                subtopics=["Deadlock Avoidance"],
                module_number="3",
            )
        ],
        concepts=[
            ExtractedConceptItem(
                name=concept_name,
                concept_type="algorithm",
                topic_name="Deadlocks",
                sub_concepts=["Safe Sequence"],
                aliases=aliases if aliases is not None else ["Bankers Algorithm"],
                mention_role="primary",
                page_number=2,
                page_numbers=[2, 4],
                evidence_text="Use Banker's algorithm to avoid deadlock.",
                confidence_score=0.95,
            ),
            ExtractedConceptItem(
                name="Deadlock",
                concept_type="concept",
                topic_name="Deadlocks",
                page_number=1,
                evidence_text="Definition of deadlock on page 1.",
                confidence_score=0.92,
            ),
        ],
        concept_relationships=[
            ExtractedConceptRelationshipItem(
                source_concept_name=concept_name,
                target_concept_name="Deadlock",
                relationship_type=RelationshipType.APPLIED_IN,
                page_number=2,
                evidence_text="Banker's algorithm handles deadlock avoidance.",
                confidence_score=0.89,
            )
        ],
        prerequisite_relationships=[
            PrerequisiteRelationshipItem(
                prerequisite_concept_name="Safe Sequence",
                dependent_concept_name=concept_name,
                page_number=2,
                evidence_text="Safe sequence must be understood to apply Banker's algorithm.",
                confidence_score=0.87,
            )
        ],
        questions=[
            ExtractedQuestionItem(
                question_number="Q1",
                question_text="Explain Banker's algorithm with an example.",
                topic_name="Deadlocks",
                question_type="long_answer",
                marks=10.0,
                difficulty="medium",
                bloom_level="understand",
                page_number=2,
                evidence_text="Q1. Explain Banker's algorithm with an example. [10M]",
                confidence_score=0.96,
                concepts=[
                    QuestionConceptMappingItem(
                        concept_name=concept_name,
                        is_primary=True,
                        relevance_score=0.97,
                        confidence_score=0.96,
                        page_number=2,
                        evidence_text="Question directly asks about Banker's algorithm.",
                    )
                ],
            ),
            # Exact duplicate question wording in same payload is deduplicated cleanly
            ExtractedQuestionItem(
                question_number="Q1",
                question_text="  explain banker's   algorithm with an example. ",
                topic_name="Deadlocks",
                page_number=2,
            ),
        ],
    )


async def test_idempotent_persistence_deduplication_provenance_and_m3_preservation(
    make_test_settings,
):
    """Repeated persistence must reuse records, avoid duplicates, keep provenance & M3 intact."""
    settings: Settings = make_test_settings("m4_idempotent.db")
    db_manager.configure(settings)
    assert db_manager.engine is not None
    assert db_manager.session_factory is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    service = IntelligencePersistenceService()

    async with db_manager.session_factory() as session:
        res1 = _make_extraction_result("doc1")
        ext_job = ExtractionJob(
            job_type="extraction",
            mongo_resource_id="670000000000000000000101",
            file_hash=res1.file_hash,
            storage_provider="postgres",
            access_scope="public",
            owner_clerk_id="user_1",
            moderation_approved=True,
            status=JobStatus.COMPLETED.value,
            extraction_result_id=res1.id,
        )
        session.add_all([res1, ext_job])
        await session.commit()
        res1_id = res1.id
        res1_snapshot = copy.deepcopy(res1.result_json)
        ext_job_id = ext_job.id
        res1_hash = res1.file_hash

    source = IntelligenceDocumentSource(
        extraction_result_id=res1_id,
        extraction_job_id=ext_job_id,
        mongo_resource_id="670000000000000000000101",
        file_hash=res1_hash,
        owner_clerk_id="user_1",
        access_scope="public",
        moderation_approved=True,
        intelligence_model="gemini-2.5-flash",
        prompt_version="m4-v1",
        schema_version="m4-v1",
    )
    payload = _sample_intelligence_payload()

    # Run 1
    async with db_manager.session_factory() as session:
        summary1 = await service.persist_document_intelligence(
            session, source=source, payload=payload
        )
        assert summary1.document_created is True
        assert summary1.subjects_created == 1
        assert summary1.topics_created == 2
        assert summary1.concepts_created == 3
        assert summary1.relationships_created == 2
        assert summary1.questions_created == 1
        assert summary1.question_concept_links_created == 1

    # Run 2 (identical extraction_result_id) -> 0 new entities, all reused
    async with db_manager.session_factory() as session:
        summary2 = await service.persist_document_intelligence(
            session, source=source, payload=payload
        )
        assert summary2.document_id == summary1.document_id
        assert summary2.document_created is False
        assert summary2.subjects_created == 0
        assert summary2.topics_created == 0
        assert summary2.concepts_created == 0
        assert summary2.relationships_created == 0
        assert summary2.questions_created == 0
        assert summary2.question_concept_links_created == 0

        # Verify provenance and Milestone 3 immutability
        m3_row = await session.get(ExtractionResult, res1_id)
        assert m3_row is not None
        assert m3_row.result_json == res1_snapshot

        doc_concepts = (await session.execute(select(DocumentConcept))).scalars().all()
        assert len(doc_concepts) == 3
        primary_link = next(dc for dc in doc_concepts if dc.page_numbers_json == [2, 4])
        assert primary_link.page_number == 2
        assert primary_link.evidence_text == "Use Banker's algorithm to avoid deadlock."
        assert primary_link.confidence_score == 0.95

        questions = (await session.execute(select(AcademicQuestion))).scalars().all()
        assert len(questions) == 1
        assert questions[0].evidence_text == "Q1. Explain Banker's algorithm with an example. [10M]"

    await db_manager.dispose()


async def test_subject_context_separation_and_alias_deduplication(make_test_settings):
    """Same concept name in different subjects stays separate; punctuation variants in same subject merge with aliases."""
    settings: Settings = make_test_settings("m4_subject_scope.db")
    db_manager.configure(settings)
    assert db_manager.engine is not None
    assert db_manager.session_factory is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    service = IntelligencePersistenceService()

    async with db_manager.session_factory() as session:
        r_os1 = _make_extraction_result("os1")
        r_os2 = _make_extraction_result("os2")
        r_dbms = _make_extraction_result("dbms1")
        session.add_all([r_os1, r_os2, r_dbms])
        await session.commit()
        r_os1_id, r_os1_hash = r_os1.id, r_os1.file_hash
        r_os2_id, r_os2_hash = r_os2.id, r_os2.file_hash
        r_dbms_id, r_dbms_hash = r_dbms.id, r_dbms.file_hash

    async with db_manager.session_factory() as session:
        # Doc 1: Operating Systems ("Banker's Algorithm" + "Deadlock")
        await service.persist_document_intelligence(
            session,
            source=IntelligenceDocumentSource(
                extraction_result_id=r_os1_id,
                mongo_resource_id="res_os1",
                file_hash=r_os1_hash,
            ),
            payload=_sample_intelligence_payload(
                subject_name="Operating Systems",
                concept_name="Banker's Algorithm",
                aliases=[],
            ),
        )
        # Doc 2: Operating Systems with punctuation variant "Bankers Algorithm" + uncertain/distinct "Page Fault"
        p_os2 = _sample_intelligence_payload(
            subject_name="Operating Systems",
            concept_name="Bankers Algorithm",
            aliases=["Safety Algorithm"],
        )
        p_os2.concepts.append(
            ExtractedConceptItem(name="Page Fault", concept_type="concept", page_number=3)
        )
        await service.persist_document_intelligence(
            session,
            source=IntelligenceDocumentSource(
                extraction_result_id=r_os2_id,
                mongo_resource_id="res_os2",
                file_hash=r_os2_hash,
            ),
            payload=p_os2,
        )
        # Doc 3: Different subject ("Database Management Systems") with "Deadlock" -> MUST stay separate from OS "Deadlock"
        await service.persist_document_intelligence(
            session,
            source=IntelligenceDocumentSource(
                extraction_result_id=r_dbms_id,
                mongo_resource_id="res_dbms",
                file_hash=r_dbms_hash,
            ),
            payload=DocumentIntelligenceResult(
                metadata=DocumentIntelligenceMetadata(
                    university_subject=UniversitySubjectMetadata(
                        university_name="University of Mumbai",
                        subject_name="Database Management Systems",
                    )
                ),
                concepts=[ExtractedConceptItem(name="Deadlock", page_number=1)],
            ),
        )

        deadlocks = (
            await session.execute(
                select(AcademicConcept).where(AcademicConcept.normalized_name == "deadlock")
            )
        ).scalars().all()
        assert len(deadlocks) == 2
        assert {d.subject_id for d in deadlocks} != set()
        assert len({d.subject_id for d in deadlocks}) == 2

        bankers = (
            await session.execute(
                select(AcademicConcept).where(
                    AcademicConcept.normalized_name == "bankers algorithm"
                )
            )
        ).scalars().all()
        assert len(bankers) == 1
        assert set(bankers[0].aliases_json or []) == {
            "Banker's Algorithm",
            "Bankers Algorithm",
            "Safety Algorithm",
        }

        # Distinct uncertain concept remains separate
        page_fault = (
            await session.execute(
                select(AcademicConcept).where(AcademicConcept.normalized_name == "page fault")
            )
        ).scalars().all()
        assert len(page_fault) == 1

    await db_manager.dispose()


async def test_persistence_rollback_and_conflict_recovery(make_test_settings):
    """Mid-flight failure rolls back cleanly; conflict helper recovers on IntegrityError."""
    settings: Settings = make_test_settings("m4_rollback_conflict.db")
    db_manager.configure(settings)
    assert db_manager.engine is not None
    assert db_manager.session_factory is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    service = IntelligencePersistenceService()

    # Missing extraction_result_id fails cleanly
    async with db_manager.session_factory() as session:
        with pytest.raises(ExtractionResultNotFoundError):
            await service.persist_document_intelligence(
                session,
                source=IntelligenceDocumentSource(
                    extraction_result_id="11111111-1111-4111-8111-111111111111",
                    mongo_resource_id="res_missing",
                    file_hash="a" * 64,
                ),
                payload=DocumentIntelligenceResult(),
            )

    async with db_manager.session_factory() as session:
        res = _make_extraction_result("rb")
        session.add(res)
        await session.commit()
        res_id, res_hash = res.id, res.file_hash

    # Simulate failure late in persistence (at _persist_questions) -> whole batch rolls back
    async with db_manager.session_factory() as session:
        with patch.object(
            service,
            "_persist_questions",
            side_effect=RuntimeError("Simulated persistence error"),
        ):
            with pytest.raises(RuntimeError, match="Simulated persistence error"):
                await service.persist_document_intelligence(
                    session,
                    source=IntelligenceDocumentSource(
                        extraction_result_id=res_id,
                        mongo_resource_id="res_rb",
                        file_hash=res_hash,
                    ),
                    payload=_sample_intelligence_payload(),
                )

        assert (await session.execute(select(AcademicDocument))).scalars().all() == []
        assert (await session.execute(select(AcademicSubject))).scalars().all() == []
        assert (await session.execute(select(AcademicConcept))).scalars().all() == []
        assert (await session.execute(select(AcademicTopic))).scalars().all() == []
        assert (await session.execute(select(ConceptRelationship))).scalars().all() == []
        assert (await session.execute(select(QuestionConcept))).scalars().all() == []

    # Simulated concurrent conflict recovery: pre-seed subject, simulate stale read returning None -> IntegrityError -> SAVEPOINT recovers and returns existing row
    async with db_manager.session_factory() as session:
        existing_subj = AcademicSubject(
            name="Algorithms",
            normalized_name="algorithms",
            normalized_university_name="",
        )
        session.add(existing_subj)
        await session.commit()
        existing_id = existing_subj.id

    async with db_manager.session_factory() as session:
        stmt = select(AcademicSubject).where(
            AcademicSubject.normalized_university_name == "",
            AcademicSubject.normalized_name == "algorithms",
        )
        real_execute = session.execute
        call_count = 0

        async def _stale_first_execute(statement, *args, **kwargs):
            nonlocal call_count
            result = await real_execute(statement, *args, **kwargs)
            call_count += 1
            if call_count == 1:
                class _EmptyResult:
                    def scalar_one_or_none(self):
                        return None

                return _EmptyResult()
            return result

        with patch.object(session, "execute", side_effect=_stale_first_execute):
            recovered, created = await _get_or_create_with_conflict_retry(
                session,
                stmt,
                lambda: AcademicSubject(
                    name="Algorithms",
                    normalized_name="algorithms",
                    normalized_university_name="",
                ),
            )
            assert created is False
            assert recovered.id == existing_id

    await db_manager.dispose()


async def test_concurrent_duplicate_persistence_creates_single_document(make_test_settings):
    """Concurrent persistence tasks for identical extraction_result_id converge on one document."""
    settings: Settings = make_test_settings("m4_concurrent.db")
    db_manager.configure(settings)
    assert db_manager.engine is not None
    assert db_manager.session_factory is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with db_manager.session_factory() as session:
        res = _make_extraction_result("conc")
        session.add(res)
        await session.commit()
        res_id, res_hash = res.id, res.file_hash

    service = IntelligencePersistenceService()
    source = IntelligenceDocumentSource(
        extraction_result_id=res_id,
        mongo_resource_id="res_conc",
        file_hash=res_hash,
    )
    payload = _sample_intelligence_payload()

    async def _run_one():
        async with db_manager.session_factory() as session:
            # Retry briefly only if SQLite database file lock contends during simultaneous writes
            for attempt in range(5):
                try:
                    return await service.persist_document_intelligence(
                        session, source=source, payload=payload
                    )
                except Exception as exc:
                    if "locked" in str(exc).lower() and attempt < 4:
                        await asyncio.sleep(0.05)
                        continue
                    raise

    results = await asyncio.gather(_run_one(), _run_one())
    assert results[0].document_id == results[1].document_id
    assert sum(1 for r in results if r.document_created) == 1

    async with db_manager.session_factory() as session:
        docs = (await session.execute(select(AcademicDocument))).scalars().all()
        assert len(docs) == 1
        questions = (await session.execute(select(AcademicQuestion))).scalars().all()
        assert len(questions) == 1

    await db_manager.dispose()


async def test_extraction_worker_isolation_skips_intelligence_jobs(make_test_settings):
    """ExtractionWorker must claim job_type='extraction' and never claim job_type='intelligence'."""
    settings: Settings = make_test_settings("m4_worker_isolation.db")
    db_manager.configure(settings)
    assert db_manager.engine is not None
    assert db_manager.session_factory is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with db_manager.session_factory() as session:
        intel_job = ExtractionJob(
            job_type="intelligence",
            mongo_resource_id="670000000000000000000301",
            file_hash="c" * 64,
            storage_provider="extraction_result",
            access_scope="public",
            moderation_approved=True,
            status=JobStatus.QUEUED.value,
        )
        ext_job = ExtractionJob(
            job_type="extraction",
            mongo_resource_id="670000000000000000000302",
            file_hash="d" * 64,
            storage_provider="postgres",
            access_scope="public",
            moderation_approved=True,
            status=JobStatus.QUEUED.value,
        )
        session.add_all([intel_job, ext_job])
        await session.commit()
        intel_id = intel_job.id
        ext_id = ext_job.id

    worker = ExtractionWorker(settings, session_factory=db_manager.session_factory)

    async with db_manager.session_factory() as session:
        claimed_intel = await worker.claim_job(session, job_id=intel_id)
        assert claimed_intel is None

        intel_row = await session.get(ExtractionJob, intel_id)
        assert intel_row is not None
        assert intel_row.status == JobStatus.QUEUED.value
        assert intel_row.attempts == 0

        claimed_ext = await worker.claim_job(session, job_id=ext_id)
        assert claimed_ext is not None
        assert claimed_ext.id == ext_id
        assert claimed_ext.status == JobStatus.PROCESSING.value
        assert claimed_ext.attempts == 1

    await db_manager.dispose()
