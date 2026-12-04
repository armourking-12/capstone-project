"""Tests for Milestone 4 ORM models, constraints, cascades, and Alembic 0003 migration."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings, get_settings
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

EXPECTED_M4_TABLES = {
    "academic_subjects",
    "academic_documents",
    "academic_topics",
    "academic_concepts",
    "concept_relationships",
    "academic_questions",
    "document_concepts",
    "question_concepts",
}


def _make_extraction_result(suffix: str = "1") -> ExtractionResult:
    file_hash = hashlib.sha256(f"doc-{suffix}".encode()).hexdigest()
    cache_key = hashlib.sha256(f"cache-{suffix}".encode()).hexdigest()
    return ExtractionResult(
        file_hash=file_hash,
        cache_key=cache_key,
        gemini_model="gemini-2.5-flash",
        prompt_version="m3-v1",
        schema_version="m3-v1",
        mime_type="application/pdf",
        file_size_bytes=2048,
        page_count=3,
        result_json={"document_title": f"Doc {suffix}", "definitions": []},
    )


def test_alembic_0003_incremental_upgrade_downgrade_and_schema_parity(
    tmp_path: Path, monkeypatch
):
    """Verify 0002 -> 0003 upgrade, zero metadata drift, and clean downgrade back to 0002."""
    db_path = tmp_path / "alembic_m4.db"
    monkeypatch.setenv("GRAPH_DATABASE_URL", f"sqlite:///{db_path.as_posix()}")

    get_settings.cache_clear()
    try:
        alembic_cfg = Config("alembic.ini")
        command.upgrade(alembic_cfg, "0002_milestone3_extraction")

        engine = create_engine(f"sqlite:///{db_path.as_posix()}")
        tables_before = set(inspect(engine).get_table_names())
        assert EXPECTED_M4_TABLES.isdisjoint(tables_before)
        engine.dispose()

        command.upgrade(alembic_cfg, "0003_milestone4_intelligence")
        engine = create_engine(f"sqlite:///{db_path.as_posix()}")
        inspector = inspect(engine)
        tables_after = set(inspector.get_table_names())
        assert EXPECTED_M4_TABLES.issubset(tables_after)
        assert "academic_universities" not in tables_after
        assert "intelligence_jobs" not in tables_after

        job_columns = {col["name"] for col in inspector.get_columns("extraction_jobs")}
        assert "job_type" in job_columns

        # Ensure ORM Base.metadata has zero structural drift against migrated 0003 schema.
        with engine.connect() as conn:
            mc = MigrationContext.configure(
                conn,
                opts={"compare_type": False, "compare_server_default": False},
            )
            diff = compare_metadata(mc, Base.metadata)
            table_or_col_diffs = [
                entry
                for entry in diff
                if entry[0] in {"add_table", "remove_table", "add_column", "remove_column"}
            ]
            assert table_or_col_diffs == []
        engine.dispose()

        command.downgrade(alembic_cfg, "0002_milestone3_extraction")
        engine = create_engine(f"sqlite:///{db_path.as_posix()}")
        inspector_downgraded = inspect(engine)
        tables_downgraded = set(inspector_downgraded.get_table_names())
        assert EXPECTED_M4_TABLES.isdisjoint(tables_downgraded)
        assert "extraction_results" in tables_downgraded
        assert "extraction_jobs" in tables_downgraded
        job_cols_downgraded = {
            col["name"] for col in inspector_downgraded.get_columns("extraction_jobs")
        }
        assert "job_type" not in job_cols_downgraded
        engine.dispose()
    finally:
        get_settings.cache_clear()


async def test_document_unique_extraction_result_and_duplicate_prevention(make_test_settings):
    """Verify 1-to-1 extraction_result_id mapping and scoped uniqueness constraints."""
    settings: Settings = make_test_settings("m4_constraints.db")
    db_manager.configure(settings)
    assert db_manager.engine is not None
    assert db_manager.session_factory is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with db_manager.session_factory() as session:
        await session.execute(text("PRAGMA foreign_keys=ON"))

        res1 = _make_extraction_result("1")
        res2 = _make_extraction_result("2")
        subj_global = AcademicSubject(
            name="Operating Systems",
            normalized_name="operating systems",
            university_name=None,
            normalized_university_name="",
        )
        session.add_all([res1, res2, subj_global])
        await session.commit()

        res1_id = res1.id
        res1_hash = res1.file_hash
        subj_global_id = subj_global.id

        # Duplicate subject within default "" university context is rejected
        session.add(
            AcademicSubject(
                name="Operating Systems ",
                normalized_name="operating systems",
                university_name=None,
                normalized_university_name="",
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        # Same normalized subject in a different university context is allowed
        subj_univ = AcademicSubject(
            name="Operating Systems",
            normalized_name="operating systems",
            university_name="Mumbai University",
            normalized_university_name="mumbai university",
        )
        doc1 = AcademicDocument(
            extraction_result_id=res1_id,
            mongo_resource_id="670000000000000000000010",
            file_hash=res1_hash,
            owner_clerk_id="user_abc",
            access_scope="public",
            moderation_approved=True,
            document_type=AcademicDocumentType.PYQ.value,
            subject_id=subj_global_id,
            confidence_score=0.92,
        )
        session.add_all([subj_univ, doc1])
        await session.commit()

        # Duplicate AcademicDocument referencing the same extraction_result_id is rejected
        session.add(
            AcademicDocument(
                extraction_result_id=res1_id,
                mongo_resource_id="670000000000000000000011",
                file_hash=res1_hash,
                owner_clerk_id="user_abc",
                access_scope="public",
                moderation_approved=True,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        # Topic uniqueness within subject
        topic1 = AcademicTopic(
            subject_id=subj_global_id,
            name="Deadlocks",
            normalized_name="deadlocks",
        )
        concept_a = AcademicConcept(
            subject_id=subj_global_id,
            name="Banker's Algorithm",
            normalized_name="bankers algorithm",
        )
        concept_b = AcademicConcept(
            subject_id=None,
            name="Paging",
            normalized_name="paging",
        )
        session.add_all([topic1, concept_a, concept_b])
        await session.commit()

        session.add(
            AcademicTopic(
                subject_id=subj_global_id,
                name="DEADLOCKS",
                normalized_name="deadlocks",
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        # Duplicate concept within same subject is rejected
        session.add(
            AcademicConcept(
                subject_id=subj_global_id,
                name="Bankers Algorithm",
                normalized_name="bankers algorithm",
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        # Duplicate unscoped concept (subject_id IS NULL) is also rejected
        session.add(
            AcademicConcept(
                subject_id=None,
                name="paging",
                normalized_name="paging",
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    await db_manager.dispose()


async def test_relationship_question_checks_and_cascades(make_test_settings):
    """Verify check constraints, relationship uniqueness, provenance fields, and cascades."""
    settings: Settings = make_test_settings("m4_cascades.db")
    db_manager.configure(settings)
    assert db_manager.engine is not None
    assert db_manager.session_factory is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with db_manager.session_factory() as session:
        await session.execute(text("PRAGMA foreign_keys=ON"))

        res = _make_extraction_result("cascade")
        ext_job = ExtractionJob(
            job_type="intelligence",
            mongo_resource_id="670000000000000000000020",
            file_hash=res.file_hash,
            storage_provider="extraction_result",
            access_scope="private",
            owner_clerk_id="user_owner",
            moderation_approved=False,
            status=JobStatus.COMPLETED.value,
        )
        subj = AcademicSubject(name="Databases", normalized_name="databases")
        session.add_all([res, ext_job, subj])
        await session.commit()

        res_id = res.id
        res_hash = res.file_hash
        ext_job_id = ext_job.id
        subj_id = subj.id

        doc = AcademicDocument(
            extraction_result_id=res_id,
            intelligence_job_id=ext_job_id,
            mongo_resource_id="670000000000000000000020",
            file_hash=res_hash,
            owner_clerk_id="user_owner",
            access_scope="private",
            moderation_approved=False,
            subject_id=subj_id,
        )
        c1 = AcademicConcept(subject_id=subj_id, name="B-Tree", normalized_name="b tree")
        c2 = AcademicConcept(subject_id=subj_id, name="B+ Tree", normalized_name="b+ tree")
        session.add_all([doc, c1, c2])
        await session.commit()

        doc_id = doc.id
        c1_id = c1.id
        c2_id = c2.id

        # Self-loop relationship rejected
        session.add(
            ConceptRelationship(
                document_id=doc_id,
                source_concept_id=c1_id,
                target_concept_id=c1_id,
                relationship_type=RelationshipType.RELATED_TO.value,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        # Invalid relationship type rejected
        session.add(
            ConceptRelationship(
                document_id=doc_id,
                source_concept_id=c1_id,
                target_concept_id=c2_id,
                relationship_type="INVENTED_TYPE",
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        # Out-of-range confidence rejected
        session.add(
            DocumentConcept(
                document_id=doc_id,
                concept_id=c1_id,
                confidence_score=1.5,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        # Invalid access_scope rejected
        res_bad = _make_extraction_result("bad-scope")
        session.add(res_bad)
        await session.commit()
        res_bad_id = res_bad.id
        session.add(
            AcademicDocument(
                extraction_result_id=res_bad_id,
                mongo_resource_id="670000000000000000000099",
                file_hash="b" * 64,
                access_scope="team",
            )
        )
        with pytest.raises(IntegrityError) as bad_scope_exc:
            await session.commit()
        assert "valid_access_scope" in str(bad_scope_exc.value).lower() or "check constraint" in str(bad_scope_exc.value).lower()
        await session.rollback()

        rel = ConceptRelationship(
            document_id=doc_id,
            source_concept_id=c1_id,
            target_concept_id=c2_id,
            relationship_type=RelationshipType.DERIVED_FROM.value,
            page_number=4,
            evidence_text="B+ tree extends B-tree leaf linkage",
            confidence_score=0.88,
        )
        doc_concept = DocumentConcept(
            document_id=doc_id,
            concept_id=c1_id,
            page_number=4,
            page_numbers_json=[4, 5],
            evidence_text="B-Tree definition on page 4",
            confidence_score=0.95,
        )
        question = AcademicQuestion(
            document_id=doc_id,
            extraction_result_id=res_id,
            subject_id=subj_id,
            question_number="Q1",
            question_text="Compare B-Tree and B+ Tree.",
            normalized_question_hash=hashlib.sha256(b"compare b tree and b+ tree").hexdigest(),
            page_number=6,
            evidence_text="Q1 (10 marks) Compare B-Tree and B+ Tree",
            confidence_score=0.91,
        )
        session.add_all([rel, doc_concept, question])
        await session.commit()

        q_id = question.id
        q_concept = QuestionConcept(
            question_id=q_id,
            concept_id=c1_id,
            is_primary=True,
            relevance_score=0.9,
            confidence_score=0.9,
            page_number=6,
            evidence_text="Question directly asks about B-Tree",
        )
        session.add(q_concept)
        await session.commit()

        # Deleting Milestone 3 ExtractionResult is restricted while AcademicDocument references it
        res_row = await session.get(ExtractionResult, res_id)
        assert res_row is not None
        await session.delete(res_row)
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

        # Deleting AcademicDocument cascades cleanly to questions, doc_concepts, relationships, question_concepts
        await session.execute(text("PRAGMA foreign_keys=ON"))
        doc_row = await session.get(AcademicDocument, doc_id)
        assert doc_row is not None
        await session.delete(doc_row)
        await session.commit()

        assert (await session.execute(select(AcademicQuestion))).scalars().all() == []
        assert (await session.execute(select(DocumentConcept))).scalars().all() == []
        assert (await session.execute(select(ConceptRelationship))).scalars().all() == []
        assert (await session.execute(select(QuestionConcept))).scalars().all() == []
        # Shared subjects, concepts, and Milestone 3 ExtractionResult rows survive document delete
        assert len((await session.execute(select(AcademicConcept))).scalars().all()) == 2
        assert await session.get(ExtractionResult, res_id) is not None
        assert len((await session.execute(select(ExtractionResult))).scalars().all()) == 2

    await db_manager.dispose()
