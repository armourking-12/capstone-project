"""Tests for Milestone 4 intelligence pipeline, routes, authorization, caching, and chatbot."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.dependencies.auth import get_current_user
from app.api.routes.chat import get_study_chat_service
from app.api.routes.intelligence import get_intelligence_gemini_service
from app.core.config import Settings
from app.database.base import Base
from app.database.connection import db_manager
from app.main import create_app
from app.models.intelligence import AcademicConcept, AcademicDocument, AcademicDocumentType, RelationshipType
from app.models.job import ExtractionJob, ExtractionResult, JobStatus
from app.schemas.auth import AuthenticatedUser
from app.schemas.intelligence import (
    DocumentIntelligenceMetadata,
    DocumentIntelligenceResult,
    ExtractedConceptItem,
    ExtractedConceptRelationshipItem,
    ExtractedQuestionItem,
    ExtractedTopicItem,
    QuestionConceptMappingItem,
    UniversitySubjectMetadata,
)
from app.services.chatbot_service import StudyChatService
from app.services.intelligence_gemini_service import GeminiIntelligenceService


class _FakeIntelligenceTransport:
    def __init__(self, payload: DocumentIntelligenceResult | None = None) -> None:
        self.calls: int = 0
        self.payload = payload or DocumentIntelligenceResult(
            metadata=DocumentIntelligenceMetadata(
                document_title="OS Deadlocks PYQ 2024",
                document_type=AcademicDocumentType.PYQ,
                university_subject=UniversitySubjectMetadata(
                    university_name="University of Mumbai",
                    subject_name="Operating Systems",
                    subject_code="CSC502",
                ),
                exam_year=2024,
                semester="5",
                summary="Question paper covering deadlocks and Banker's algorithm.",
                confidence_score=0.95,
            ),
            topics=[
                ExtractedTopicItem(
                    name="Deadlocks",
                    subtopics=["Deadlock Avoidance"],
                    module_number="Module 3",
                    page_number=1,
                )
            ],
            concepts=[
                ExtractedConceptItem(
                    name="Banker's Algorithm",
                    concept_type="algorithm",
                    topic_name="Deadlocks",
                    aliases=["Bankers Algorithm"],
                    mention_role="primary",
                    page_number=2,
                    page_numbers=[2],
                    evidence_text="Explain Banker's algorithm with safe state checks.",
                    confidence_score=0.96,
                ),
                ExtractedConceptItem(
                    name="Deadlock Avoidance",
                    concept_type="concept",
                    topic_name="Deadlocks",
                    page_number=2,
                    evidence_text="Deadlock avoidance requires prior resource claims.",
                    confidence_score=0.91,
                ),
            ],
            concept_relationships=[
                ExtractedConceptRelationshipItem(
                    source_concept_name="Banker's Algorithm",
                    target_concept_name="Deadlock Avoidance",
                    relationship_type=RelationshipType.APPLIED_IN,
                    page_number=2,
                    evidence_text="Banker's algorithm is used for deadlock avoidance.",
                    confidence_score=0.9,
                )
            ],
            questions=[
                ExtractedQuestionItem(
                    question_number="Q3(a)",
                    question_text="Explain Banker's algorithm for deadlock avoidance.",
                    topic_name="Deadlocks",
                    question_type="long_answer",
                    marks=10.0,
                    difficulty="medium",
                    bloom_level="understand",
                    page_number=2,
                    evidence_text="Q3(a) Explain Banker's algorithm [10M]",
                    confidence_score=0.95,
                    concepts=[
                        QuestionConceptMappingItem(
                            concept_name="Banker's Algorithm",
                            is_primary=True,
                            relevance_score=0.98,
                            confidence_score=0.95,
                        )
                    ],
                )
            ],
        )

    def generate_structured_from_text(self, **_kwargs: Any) -> Any:
        self.calls += 1
        return SimpleNamespace(
            parsed=self.payload,
            usage_metadata=SimpleNamespace(
                prompt_token_count=320,
                candidates_token_count=410,
                total_token_count=730,
            ),
        )


class _FakeChatTransport:
    def __init__(self) -> None:
        self.calls: int = 0

    def generate_structured_from_text(self, *, prompt: str, **_kwargs: Any) -> Any:
        self.calls += 1
        return SimpleNamespace(
            parsed={
                "answer": (
                    "**Banker's Algorithm** prevents deadlocks by checking whether granting a "
                    "resource request keeps the system in a safe sequence (see *OS Deadlocks PYQ 2024*, p. 2)."
                ),
                "cited_source_indices": [0],
            },
            usage_metadata=SimpleNamespace(
                prompt_token_count=180,
                candidates_token_count=90,
                total_token_count=270,
            ),
        )


async def _seed_m3_job(
    *,
    suffix: str,
    access_scope: str = "public",
    moderation_approved: bool = True,
    owner_clerk_id: str = "user_owner",
    mongo_resource_id: str | None = None,
) -> tuple[str, str]:
    file_hash = hashlib.sha256(f"m3-{suffix}".encode()).hexdigest()
    cache_key = hashlib.sha256(f"m3-cache-{suffix}".encode()).hexdigest()
    res = ExtractionResult(
        file_hash=file_hash,
        cache_key=cache_key,
        gemini_model="gemini-2.5-flash",
        prompt_version="v1.0",
        schema_version="v1.0",
        mime_type="application/pdf",
        file_size_bytes=4096,
        page_count=2,
        result_json={
            "document_title": f"Sample Doc {suffix}",
            "subject_name": "Operating Systems",
            "questions_and_answers": [
                {
                    "question_number": "Q3(a)",
                    "question_text": "Explain Banker's algorithm for deadlock avoidance.",
                    "marks": "10",
                    "page_number": 2,
                }
            ],
        },
    )
    assert db_manager.session_factory is not None
    async with db_manager.session_factory() as session:
        session.add(res)
        await session.flush()
        job = ExtractionJob(
            job_type="extraction",
            mongo_resource_id=mongo_resource_id or f"mongo_{suffix}",
            file_hash=file_hash,
            storage_provider="postgres",
            access_scope=access_scope,
            owner_clerk_id=owner_clerk_id,
            document_title=f"Sample Doc {suffix}",
            mime_type="application/pdf",
            file_size_bytes=4096,
            moderation_approved=moderation_approved,
            privacy_consent_granted=True,
            extraction_result_id=res.id,
            status=JobStatus.COMPLETED.value,
        )
        session.add(job)
        await session.commit()
        return job.id, res.id


def _make_user(clerk_user_id: str) -> AuthenticatedUser:
    return AuthenticatedUser(
        clerk_user_id=clerk_user_id,
        issuer="https://clerk.example.test",
        issued_at=1700000000,
        expires_at=1900000000,
    )


def _make_m4_settings(make_test_settings, name: str, **overrides: Any) -> Settings:
    base = make_test_settings(name)
    data = base.model_dump()
    data.update(
        {
            "gemini_enabled": True,
            "gemini_api_key": "fake-gemini-key-for-unit-tests",
            "gemini_model": "gemini-2.5-flash",
            "allow_dev_extraction_input": True,
            **overrides,
        }
    )
    return Settings(**data)


async def test_intelligence_pipeline_cache_hit_version_invalidation_and_queries(
    make_test_settings,
):
    """Verify M4 job execution, zero-call cache hit, version invalidation, and read APIs."""
    settings = _make_m4_settings(make_test_settings, "m4_api.db")
    db_manager.configure(settings)
    assert db_manager.engine is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    job_id, result_id = await _seed_m3_job(
        suffix="pub1",
        access_scope="public",
        moderation_approved=True,
        owner_clerk_id="user_uploader",
        mongo_resource_id="670000000000000000000501",
    )

    transport = _FakeIntelligenceTransport()
    app = create_app(settings_override=settings)
    caller = _make_user("user_student")
    app.dependency_overrides[get_current_user] = lambda: caller
    app.dependency_overrides[get_intelligence_gemini_service] = (
        lambda: GeminiIntelligenceService(settings, transport=transport)
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # Unmatched mongo_resource_id must fail 403
        mismatch = await client.post(
            "/api/v1/intelligence/jobs",
            json={
                "extraction_job_id": job_id,
                "mongo_resource_id": "670000000000000000000999",
            },
        )
        assert mismatch.status_code == 403

        # Run 1 -> invokes Gemini transport once
        res1 = await client.post(
            "/api/v1/intelligence/jobs",
            json={
                "extraction_job_id": job_id,
                "mongo_resource_id": "670000000000000000000501",
            },
        )
        assert res1.status_code == 200
        body1 = res1.json()
        assert body1["status"] == "completed"
        assert body1["cache_hit"] is False
        assert body1["document_id"]
        assert transport.calls == 1

        intel_job_id = body1["job_id"]
        doc_id = body1["document_id"]

        # Run 2 -> cache hit! Zero additional Gemini calls
        res2 = await client.post(
            "/api/v1/intelligence/jobs",
            json={"extraction_result_id": result_id},
        )
        assert res2.status_code == 200
        body2 = res2.json()
        assert body2["cache_hit"] is True
        assert body2["document_id"] == doc_id
        assert transport.calls == 1

        # Job & document query routes
        status_resp = await client.get(f"/api/v1/intelligence/jobs/{intel_job_id}")
        assert status_resp.status_code == 200
        assert status_resp.json()["document_id"] == doc_id

        result_resp = await client.get(f"/api/v1/intelligence/jobs/{intel_job_id}/result")
        assert result_resp.status_code == 200
        assert result_resp.json()["document_id"] == doc_id
        assert (
            result_resp.json()["intelligence"]["metadata"]["university_subject"]["subject_name"]
            == "Operating Systems"
        )

        by_res = await client.get(
            "/api/v1/intelligence/documents/by-resource/670000000000000000000501"
        )
        assert by_res.status_code == 200
        knowledge = by_res.json()
        assert knowledge["document_id"] == doc_id
        assert len(knowledge["concepts"]) == 2
        assert len(knowledge["relationships"]) == 1
        assert len(knowledge["questions"]) == 1

        concepts_resp = await client.get(f"/api/v1/intelligence/documents/{doc_id}/concepts")
        assert concepts_resp.status_code == 200
        assert len(concepts_resp.json()["concepts"]) == 2

        questions_resp = await client.get(f"/api/v1/intelligence/documents/{doc_id}/questions")
        assert questions_resp.status_code == 200
        assert len(questions_resp.json()) == 1
        assert questions_resp.json()[0]["concepts"][0]["concept_name"] == "Banker's Algorithm"

        concept_id = knowledge["concepts"][0]["concept_id"]
        concept_resp = await client.get(f"/api/v1/intelligence/concepts/{concept_id}")
        assert concept_resp.status_code == 200
        assert len(concept_resp.json()["documents"]) == 1

    # Prompt version bump invalidates cache cleanly
    bumped_settings = _make_m4_settings(
        make_test_settings,
        "m4_api.db",
        gemini_intelligence_prompt_version="m4-v2.0",
    )
    app.dependency_overrides[get_intelligence_gemini_service] = (
        lambda: GeminiIntelligenceService(bumped_settings, transport=transport)
    )
    from app.core.config import get_settings

    app.dependency_overrides[get_settings] = lambda: bumped_settings
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        res3 = await client.post(
            "/api/v1/intelligence/jobs",
            json={"extraction_result_id": result_id},
        )
        assert res3.status_code == 200
        assert res3.json()["cache_hit"] is False
        assert transport.calls == 2

    await db_manager.dispose()


async def test_intelligence_strict_authorization_and_concept_isolation(
    make_test_settings,
):
    """Unauthenticated calls return 401; private/unapproved documents are blocked for non-owners."""
    settings = _make_m4_settings(make_test_settings, "m4_authz.db")
    db_manager.configure(settings)
    assert db_manager.engine is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    unapproved_job_id, _ = await _seed_m3_job(
        suffix="unapproved",
        access_scope="public",
        moderation_approved=False,
        owner_clerk_id="user_owner",
        mongo_resource_id="res_unapproved",
    )
    private_job_id, _ = await _seed_m3_job(
        suffix="private",
        access_scope="private",
        moderation_approved=False,
        owner_clerk_id="user_owner",
        mongo_resource_id="res_private",
    )

    transport = _FakeIntelligenceTransport()
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_intelligence_gemini_service] = (
        lambda: GeminiIntelligenceService(settings, transport=transport)
    )

    # 1. No auth -> 401
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as unauth_client:
        unauth = await unauth_client.post(
            "/api/v1/intelligence/jobs",
            json={"extraction_job_id": unapproved_job_id},
        )
        assert unauth.status_code == 401

    # 2. Other user cannot process unapproved or private doc -> 403
    other_user = _make_user("user_stranger")
    app.dependency_overrides[get_current_user] = lambda: other_user
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as stranger_client:
        r_unapproved = await stranger_client.post(
            "/api/v1/intelligence/jobs",
            json={"extraction_job_id": unapproved_job_id},
        )
        assert r_unapproved.status_code == 403

        r_priv = await stranger_client.post(
            "/api/v1/intelligence/jobs",
            json={"extraction_job_id": private_job_id},
        )
        assert r_priv.status_code == 403
        assert transport.calls == 0

    # 3. Owner CAN process private doc; non-owner still cannot read its knowledge or concepts
    owner_user = _make_user("user_owner")
    app.dependency_overrides[get_current_user] = lambda: owner_user
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as owner_client:
        r_owner = await owner_client.post(
            "/api/v1/intelligence/jobs",
            json={"extraction_job_id": private_job_id},
        )
        assert r_owner.status_code == 200
        priv_doc_id = r_owner.json()["document_id"]
        knowledge = (
            await owner_client.get(f"/api/v1/intelligence/documents/{priv_doc_id}/knowledge")
        ).json()
        priv_concept_id = knowledge["concepts"][0]["concept_id"]

    app.dependency_overrides[get_current_user] = lambda: other_user
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as stranger_client:
        assert (
            await stranger_client.get(
                f"/api/v1/intelligence/documents/{priv_doc_id}/knowledge"
            )
        ).status_code == 403
        assert (
            await stranger_client.get(f"/api/v1/intelligence/concepts/{priv_concept_id}")
        ).status_code == 403
        assert (
            await stranger_client.post(
                "/api/v1/chat/ask",
                json={"message": "Explain Banker's algorithm", "document_id": priv_doc_id},
            )
        ).status_code == 403

    await db_manager.dispose()


async def test_study_chatbot_grounded_response_cache_hit_and_budget(make_test_settings):
    """Verify Study AI chatbot grounding, citations, caching, and budget limits."""
    settings = _make_m4_settings(
        make_test_settings, "m4_chat.db", gemini_daily_request_limit=2
    )
    db_manager.configure(settings)
    assert db_manager.engine is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    job_id, _ = await _seed_m3_job(
        suffix="chat1",
        access_scope="public",
        moderation_approved=True,
        owner_clerk_id="user_uploader",
        mongo_resource_id="670000000000000000000777",
    )

    intel_transport = _FakeIntelligenceTransport()
    chat_transport = _FakeChatTransport()

    app = create_app(settings_override=settings)
    caller = _make_user("user_student")
    app.dependency_overrides[get_current_user] = lambda: caller
    app.dependency_overrides[get_intelligence_gemini_service] = (
        lambda: GeminiIntelligenceService(settings, transport=intel_transport)
    )
    app.dependency_overrides[get_study_chat_service] = (
        lambda: StudyChatService(settings, transport=chat_transport)
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # First index the public approved document (uses 1 of 2 daily requests)
        idx_res = await client.post(
            "/api/v1/intelligence/jobs",
            json={"extraction_job_id": job_id},
        )
        assert idx_res.status_code == 200

        # Ask chatbot against the indexed resource (uses 2 of 2 daily requests)
        chat1 = await client.post(
            "/api/v1/chat/ask",
            json={
                "message": "How does Banker's algorithm avoid deadlock?",
                "mongo_resource_id": "670000000000000000000777",
            },
        )
        assert chat1.status_code == 200
        data1 = chat1.json()
        assert data1["document_indexed"] is True
        assert data1["cache_hit"] is False
        assert data1["grounded_document_count"] == 1
        assert len(data1["citations"]) >= 1
        assert data1["citations"][0]["mongo_resource_id"] == "670000000000000000000777"
        assert len(data1["related_concepts"]) == 2
        assert len(data1["practice_questions"]) == 1
        assert chat_transport.calls == 1

        # Repeat exact same single-turn query -> served from cache EVEN THOUGH daily limit (2) is reached!
        chat2 = await client.post(
            "/api/v1/chat/ask",
            json={
                "message": "how does banker's algorithm avoid deadlock?",
                "mongo_resource_id": "670000000000000000000777",
            },
        )
        assert chat2.status_code == 200
        assert chat2.json()["cache_hit"] is True
        assert chat_transport.calls == 1

        # Global platform knowledge search query -> blocked by daily limit (2/2) on cache miss!
        chat3 = await client.post(
            "/api/v1/chat/ask",
            json={"message": "Tell me about Deadlock Avoidance"},
        )
        assert chat3.status_code == 429

    await db_manager.dispose()


async def test_study_chatbot_ingests_mongodb_full_metadata_hints(make_test_settings):
    """Chatbot grounds responses using rich MongoDB aiMetadata even before Neon M4 indexing."""
    settings = _make_m4_settings(make_test_settings, "m4_chat_mongo_hints.db")
    db_manager.configure(settings)
    assert db_manager.engine is not None

    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    captured_prompts: list[str] = []

    class _RecordingChatTransport(_FakeChatTransport):
        def generate_structured_from_text(self, *, prompt: str, **kwargs: Any) -> Any:
            captured_prompts.append(prompt)
            return super().generate_structured_from_text(prompt=prompt, **kwargs)

    chat_transport = _RecordingChatTransport()
    app = create_app(settings_override=settings)
    caller = _make_user("user_student")
    app.dependency_overrides[get_current_user] = lambda: caller
    app.dependency_overrides[get_study_chat_service] = (
        lambda: StudyChatService(settings, transport=chat_transport)
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        res = await client.post(
            "/api/v1/chat/ask",
            json={
                "message": "What questions were asked about B+ Trees in this DBMS paper?",
                "catalog_hints": [
                    {
                        "mongo_resource_id": "670000000000000000000888",
                        "title": "DBMS End-Term 2024",
                        "subject": "Database Management Systems",
                        "university": "GGSIPU",
                        "resource_type": "PYQ",
                        "semester": 4,
                        "year": 2024,
                        "course": "B.Tech CSE",
                        "exam_type": "End-Term",
                        "summary": "Covers normalization, B+ Tree indexing, and ACID transactions.",
                        "topics": ["Indexing", "Normalization"],
                        "concepts": ["B+ Tree", "BCNF"],
                        "definitions": [
                            {
                                "term": "B+ Tree",
                                "definition": "Balanced search tree storing records only at leaf nodes.",
                                "page_number": 1,
                            }
                        ],
                        "questions": [
                            {
                                "question_number": "Q2(b)",
                                "question_text": "Explain insertion in a B+ Tree of order 4.",
                                "marks": "10",
                                "topic": "Indexing",
                                "page_number": 2,
                            }
                        ],
                    }
                ],
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["document_indexed"] is True
        assert body["grounded_document_count"] == 1
        assert len(body["related_concepts"]) == 2
        assert len(body["practice_questions"]) == 1
        assert body["practice_questions"][0]["question_number"] == "Q2(b)"
        assert body["practice_questions"][0]["marks"] == 10.0
        assert "Explain insertion in a B+ Tree of order 4." in captured_prompts[0]

    await db_manager.dispose()
