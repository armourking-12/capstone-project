"""Tests for Milestone 3 Gemini document extraction, caching, quotas, retries, and security."""

from __future__ import annotations

import io
import json
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from google.genai import errors as genai_errors
from httpx import ASGITransport, AsyncClient
from pypdf import PdfWriter
from sqlalchemy import select

from app.api.dependencies.auth import get_current_user
from app.api.routes.extraction import get_gemini_service
from app.core.config import Settings
from app.database.base import Base
from app.database.connection import db_manager
from app.main import create_app
from app.models.job import CacheEntry, ExtractionJob, ExtractionResult, JobStatus, UsageMetric
from app.schemas.auth import AuthenticatedUser
from app.schemas.extraction import (
    ConfidenceIndicators,
    DocumentExtractionResult,
    ExtractedEquation,
    ExtractedQuestionAnswer,
    ExtractionWarning,
    PageReference,
)
from app.services.gemini_service import (
    GeminiConfigurationError,
    GeminiDisabledError,
    GeminiExtractionError,
    GeminiExtractionService,
)
from app.workers.extraction_worker import ExtractionWorker


def _make_sample_pdf_bytes(pages: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_sample_png_bytes() -> bytes:
    # Valid 1x1 PNG header + minimal IHDR/IEND bytes (sufficient for signature validation)
    return (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc```\x00\x00\x00\x04\x00\x01\xf6\x178U"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def _sample_extraction_model(title: str = "DBMS Normalization PYQ") -> DocumentExtractionResult:
    return DocumentExtractionResult(
        document_title=title,
        university_name="Example University",
        subject_name="Database Management Systems",
        subject_code="CS301",
        semester=5,
        academic_year="2024-2025",
        document_type="PYQ",
        examination_type="End-Term",
        language="English",
        page_count=1,
        main_topics=["Database Normalization", "Functional Dependencies"],
        subtopics=["1NF", "2NF", "3NF", "BCNF"],
        questions_and_answers=[
            ExtractedQuestionAnswer(
                question_number="Q1",
                question_text="Explain 3NF vs BCNF with an example.",
                marks="10",
                topic="Normalization",
                page_number=1,
                uncertain=False,
            )
        ],
        mathematical_equations=[
            ExtractedEquation(
                raw_expression="X -> Y",
                latex=r"X \rightarrow Y",
                context="Functional dependency",
                page_number=1,
                uncertain=False,
            )
        ],
        important_technical_terms=["BCNF", "3NF", "Transitive Dependency"],
        page_references=[
            PageReference(page_number=1, summary="Normalization questions", content_types=["PYQ"])
        ],
        confidence_indicators=ConfidenceIndicators(
            overall_confidence=0.92,
            handwriting_legibility="not_applicable",
            math_notation_clarity="high",
            scan_quality="high",
        ),
        warnings=[
            ExtractionWarning(
                code="FAINT_MARGIN_NOTE",
                message="Margin note on page 1 is partially clipped.",
                page_number=1,
                severity="info",
            )
        ],
    )


class _FakeGeminiTransport:
    def __init__(self, handler):
        self._handler = handler
        self.calls: int = 0

    def generate_structured_extraction(self, **kwargs: Any) -> Any:
        self.calls += 1
        return self._handler(self.calls, kwargs)


def _make_settings(
    tmp_path: Path,
    db_name: str = "m3_test.db",
    **overrides: Any,
) -> Settings:
    params: dict[str, Any] = {
        "_env_file": None,
        "environment": "test",
        "graph_database_url": f"sqlite+aiosqlite:///{(tmp_path / db_name).as_posix()}",
        "gemini_enabled": True,
        "gemini_api_key": "fake-test-gemini-key-never-real",
        "gemini_model": "gemini-2.5-flash",
        "gemini_max_retries": 2,
        "gemini_retry_base_seconds": 0.1,
        "gemini_retry_max_seconds": 1.0,
        "gemini_request_timeout": 5.0,
        "gemini_daily_request_limit": 10,
        "gemini_monthly_request_limit": 100,
        "gemini_max_daily_input_tokens": 50_000,
        "gemini_max_daily_output_tokens": 20_000,
        "gemini_daily_token_limit": 70_000,
        "max_file_size_mb": 1,
        "max_pages_per_document": 5,
    }
    params.update(overrides)
    return Settings(**params)


def _fake_user(clerk_id: str = "user_m3_student_1") -> AuthenticatedUser:
    return AuthenticatedUser(
        clerk_user_id=clerk_id,
        issuer="https://clerk.example.test",
        issued_at=100,
        expires_at=9999999999,
    )


async def _setup_app_and_db(settings: Settings, transport: _FakeGeminiTransport | None = None):
    app = create_app(settings_override=settings)
    db_manager.configure(settings)
    assert db_manager.engine is not None
    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    gemini_service = GeminiExtractionService(settings, transport=transport)
    app.dependency_overrides[get_gemini_service] = lambda: gemini_service
    return app, gemini_service


# ---------------------------------------------------------------------------
# 1. Gemini Service Unit Tests (Success, JSON fallback, Malformed, Retries, Timeout)
# ---------------------------------------------------------------------------


async def test_gemini_service_success_and_usage_metadata(tmp_path: Path):
    settings = _make_settings(tmp_path)
    expected = _sample_extraction_model()

    def handler(_call: int, kwargs: dict[str, Any]):
        assert kwargs["model"] == "gemini-2.5-flash"
        return SimpleNamespace(
            parsed=expected,
            text=None,
            usage_metadata=SimpleNamespace(
                prompt_token_count=320,
                candidates_token_count=180,
                total_token_count=500,
            ),
        )

    transport = _FakeGeminiTransport(handler)
    service = GeminiExtractionService(settings, transport=transport)
    out = await service.extract_document(
        file_bytes=_make_sample_pdf_bytes(), mime_type="application/pdf"
    )

    assert transport.calls == 1
    assert out.result.document_title == "DBMS Normalization PYQ"
    assert out.result.mathematical_equations[0].latex == r"X \rightarrow Y"
    assert out.input_tokens == 320
    assert out.output_tokens == 180
    assert out.total_tokens == 500


async def test_gemini_service_parses_json_text_and_rejects_malformed_json(tmp_path: Path):
    settings = _make_settings(tmp_path)
    valid_json = json.dumps(_sample_extraction_model("Text Fallback").model_dump(mode="json"))

    t_valid = _FakeGeminiTransport(
        lambda _c, _k: SimpleNamespace(parsed=None, text=f"```json\n{valid_json}\n```", usage_metadata=None)
    )
    service_valid = GeminiExtractionService(settings, transport=t_valid)
    out = await service_valid.extract_document(
        file_bytes=_make_sample_png_bytes(), mime_type="image/png"
    )
    assert out.result.document_title == "Text Fallback"
    assert out.input_tokens is None  # Never invented when Gemini omits usage_metadata

    t_bad = _FakeGeminiTransport(
        lambda _c, _k: SimpleNamespace(parsed=None, text="{bad json", usage_metadata=None)
    )
    service_bad = GeminiExtractionService(settings, transport=t_bad)
    with pytest.raises(GeminiExtractionError) as exc_info:
        await service_bad.extract_document(
            file_bytes=_make_sample_png_bytes(), mime_type="image/png"
        )
    assert exc_info.value.error_code == "INVALID_GEMINI_RESPONSE"
    assert t_bad.calls == 1  # Does not retry malformed JSON infinitely


async def test_gemini_service_retries_rate_limit_and_timeout_and_stops_on_400(tmp_path: Path):
    settings = _make_settings(tmp_path, gemini_max_retries=2, gemini_request_timeout=5.0)
    expected = _sample_extraction_model("Recovered After 429")

    # Rate limit 429 with Retry-After -> succeeds on attempt 2
    def rate_limit_then_ok(call: int, _kwargs: dict[str, Any]):
        if call == 1:
            fake_resp = SimpleNamespace(headers={"Retry-After": "0.1"})
            raise genai_errors.APIError(429, {"error": {"message": "Quota"}}, response=fake_resp)
        return SimpleNamespace(parsed=expected, usage_metadata=None)

    t_retry = _FakeGeminiTransport(rate_limit_then_ok)
    out = await GeminiExtractionService(settings, transport=t_retry).extract_document(
        file_bytes=_make_sample_pdf_bytes(), mime_type="application/pdf"
    )
    assert t_retry.calls == 2
    assert out.result.document_title == "Recovered After 429"

    # Persistent timeout -> fails with GEMINI_TIMEOUT after 1 + max_retries attempts
    t_timeout = _FakeGeminiTransport(lambda _c, _k: (_ for _ in ()).throw(TimeoutError("timed out")))
    with pytest.raises(GeminiExtractionError) as exc_to:
        await GeminiExtractionService(settings, transport=t_timeout).extract_document(
            file_bytes=_make_sample_pdf_bytes(), mime_type="application/pdf"
        )
    assert exc_to.value.error_code == "GEMINI_TIMEOUT"
    assert t_timeout.calls == 3

    # Non-retryable 400 -> fails immediately without retrying
    def bad_request(_c: int, _k: dict[str, Any]):
        raise genai_errors.APIError(400, {"error": {"message": "Invalid argument"}})

    t_400 = _FakeGeminiTransport(bad_request)
    with pytest.raises(GeminiExtractionError) as exc_400:
        await GeminiExtractionService(settings, transport=t_400).extract_document(
            file_bytes=_make_sample_pdf_bytes(), mime_type="application/pdf"
        )
    assert exc_400.value.error_code == "GEMINI_API_ERROR"
    assert t_400.calls == 1


async def test_gemini_disabled_and_missing_api_key(tmp_path: Path):
    disabled_settings = _make_settings(tmp_path, gemini_enabled=False)
    with pytest.raises(GeminiDisabledError):
        GeminiExtractionService(disabled_settings).ensure_ready()

    missing_key_settings = _make_settings(tmp_path, gemini_enabled=True, gemini_api_key="")
    with pytest.raises(GeminiConfigurationError):
        GeminiExtractionService(missing_key_settings).ensure_ready()


# ---------------------------------------------------------------------------
# 2. API Security, File Validation, Pipeline Lifecycle, Caching, Dedup & Budget
# ---------------------------------------------------------------------------


async def test_extraction_requires_auth_and_rejects_private_or_unapproved_docs(tmp_path: Path):
    settings = _make_settings(tmp_path, db_name="authz_m3.db")
    app, _ = await _setup_app_and_db(settings)
    pdf_bytes = _make_sample_pdf_bytes()

    try:
        # 1. Unauthenticated request -> 401
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            res_unauth = await client.post(
                "/api/v1/extraction/jobs",
                files={"file": ("notes.pdf", pdf_bytes, "application/pdf")},
                data={"mongo_resource_id": "res_1", "moderation_approved": "true", "privacy_consent_granted": "true"},
            )
            assert res_unauth.status_code == 401

        # Authenticated user checks
        app.dependency_overrides[get_current_user] = lambda: _fake_user()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            # 2. Private document -> 403
            res_priv = await client.post(
                "/api/v1/extraction/jobs",
                files={"file": ("notes.pdf", pdf_bytes, "application/pdf")},
                data={
                    "mongo_resource_id": "res_1",
                    "access_scope": "private",
                    "moderation_approved": "true",
                    "privacy_consent_granted": "true",
                },
            )
            assert res_priv.status_code == 403

            # 3. Unapproved document -> 403
            res_unapproved = await client.post(
                "/api/v1/extraction/jobs",
                files={"file": ("notes.pdf", pdf_bytes, "application/pdf")},
                data={
                    "mongo_resource_id": "res_1",
                    "access_scope": "public",
                    "moderation_approved": "false",
                    "privacy_consent_granted": "true",
                },
            )
            assert res_unapproved.status_code == 403

            # 4. Missing privacy consent -> 403
            res_no_consent = await client.post(
                "/api/v1/extraction/jobs",
                files={"file": ("notes.pdf", pdf_bytes, "application/pdf")},
                data={
                    "mongo_resource_id": "res_1",
                    "access_scope": "public",
                    "moderation_approved": "true",
                    "privacy_consent_granted": "false",
                },
            )
            assert res_no_consent.status_code == 403
    finally:
        await db_manager.dispose()


async def test_extraction_rejects_invalid_mime_empty_and_oversized_files(tmp_path: Path):
    settings = _make_settings(tmp_path, db_name="val_m3.db", max_file_size_mb=1)
    app, _ = await _setup_app_and_db(settings)
    app.dependency_overrides[get_current_user] = lambda: _fake_user()

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            common = {
                "mongo_resource_id": "res_val",
                "access_scope": "public",
                "moderation_approved": "true",
                "privacy_consent_granted": "true",
            }
            # Invalid MIME type
            r_mime = await client.post(
                "/api/v1/extraction/jobs",
                files={"file": ("bad.txt", b"hello", "text/plain")},
                data=common,
            )
            assert r_mime.status_code == 415

            # Spoofed PDF signature
            r_spoof = await client.post(
                "/api/v1/extraction/jobs",
                files={"file": ("fake.pdf", b"NOT_A_PDF_BYTES", "application/pdf")},
                data=common,
            )
            assert r_spoof.status_code == 400
            assert r_spoof.json()["detail"]["error_code"] == "INVALID_FILE_SIGNATURE"

            # Empty document
            r_empty = await client.post(
                "/api/v1/extraction/jobs",
                files={"file": ("empty.pdf", b"", "application/pdf")},
                data=common,
            )
            assert r_empty.status_code == 400
            assert r_empty.json()["detail"]["error_code"] == "EMPTY_DOCUMENT"

            # Oversized document (> 1 MB)
            oversized = b"%PDF-1.4\n" + (b"0" * (1024 * 1024 + 100))
            r_big = await client.post(
                "/api/v1/extraction/jobs",
                files={"file": ("big.pdf", oversized, "application/pdf")},
                data=common,
            )
            assert r_big.status_code == 413
            assert r_big.json()["detail"]["error_code"] == "DOCUMENT_TOO_LARGE"
    finally:
        await db_manager.dispose()


async def test_extraction_lifecycle_cache_hit_and_prompt_version_invalidation(tmp_path: Path):
    settings_v1 = _make_settings(tmp_path, db_name="lifecycle_m3.db", gemini_extraction_prompt_version="v1.0")
    transport = _FakeGeminiTransport(
        lambda _c, _k: SimpleNamespace(
            parsed=_sample_extraction_model("Lifecycle PYQ"),
            usage_metadata=SimpleNamespace(
                prompt_token_count=200,
                candidates_token_count=100,
                total_token_count=300,
            ),
        )
    )
    app, _ = await _setup_app_and_db(settings_v1, transport=transport)
    app.dependency_overrides[get_current_user] = lambda: _fake_user()
    pdf_bytes = _make_sample_pdf_bytes(pages=2)

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            form_data = {
                "mongo_resource_id": "res_lifecycle_1",
                "access_scope": "public",
                "moderation_approved": "true",
                "privacy_consent_granted": "true",
                "document_title": "DBMS PYQ 2024",
            }
            # 1. Initial submission -> cache miss -> background worker completes
            submit_1 = await client.post(
                "/api/v1/extraction/jobs",
                files={"file": ("pyq.pdf", pdf_bytes, "application/pdf")},
                data=form_data,
            )
            assert submit_1.status_code == 202
            job_id_1 = submit_1.json()["job_id"]
            assert transport.calls == 1

            status_res = await client.get(f"/api/v1/extraction/jobs/{job_id_1}")
            assert status_res.status_code == 200
            assert status_res.json()["status"] == "completed"
            assert status_res.json()["cache_hit"] is False

            result_res = await client.get(f"/api/v1/extraction/jobs/{job_id_1}/result")
            assert result_res.status_code == 200
            body = result_res.json()
            assert body["extraction"]["document_title"] == "Lifecycle PYQ"
            assert body["usage"]["input_tokens"] == 200

            # 2. Identical document submitted again -> cache hit, 0 extra Gemini calls
            submit_2 = await client.post(
                "/api/v1/extraction/jobs",
                files={"file": ("pyq_copy.pdf", pdf_bytes, "application/pdf")},
                data=form_data,
            )
            assert submit_2.status_code == 200
            assert submit_2.json()["status"] == "completed"
            assert submit_2.json()["cache_hit"] is True
            assert transport.calls == 1  # Still 1!

        # 3. Changing prompt version invalidates cache and triggers a fresh Gemini call
        settings_v2 = _make_settings(tmp_path, db_name="lifecycle_m3.db", gemini_extraction_prompt_version="v2.0")
        app_v2 = create_app(settings_override=settings_v2)
        app_v2.dependency_overrides[get_gemini_service] = lambda: GeminiExtractionService(
            settings_v2, transport=transport
        )
        app_v2.dependency_overrides[get_current_user] = lambda: _fake_user()

        async with AsyncClient(transport=ASGITransport(app=app_v2), base_url="http://testserver") as client_v2:
            submit_v2 = await client_v2.post(
                "/api/v1/extraction/jobs",
                files={"file": ("pyq.pdf", pdf_bytes, "application/pdf")},
                data=form_data,
            )
            assert submit_v2.status_code == 202
            assert submit_v2.json()["cache_hit"] is False
            assert transport.calls == 2
    finally:
        await db_manager.dispose()


async def test_concurrent_duplicate_job_prevention_and_worker_single_claim(tmp_path: Path):
    settings = _make_settings(tmp_path, db_name="dedup_m3.db")
    transport = _FakeGeminiTransport(
        lambda _c, _k: SimpleNamespace(parsed=_sample_extraction_model(), usage_metadata=None)
    )
    app, gemini_service = await _setup_app_and_db(settings, transport=transport)
    pdf_bytes = _make_sample_pdf_bytes()

    try:
        from app.services.extraction_pipeline import ExtractionPipelineService

        pipeline = ExtractionPipelineService(settings, gemini_service=gemini_service)
        assert db_manager.session_factory is not None
        async with db_manager.session_factory() as session:
            user = _fake_user()
            outcome_1, _ = await pipeline.submit_document_job(
                session,
                current_user=user,
                file_bytes=pdf_bytes,
                declared_mime_type="application/pdf",
                mongo_resource_id="res_dup_1",
                access_scope="public",
                moderation_approved=True,
                privacy_consent_granted=True,
            )
            assert outcome_1.should_enqueue_background is True
            assert outcome_1.deduplicated_existing_job is False

            # Second concurrent submission while job is still pending returns existing job
            outcome_2, _ = await pipeline.submit_document_job(
                session,
                current_user=user,
                file_bytes=pdf_bytes,
                declared_mime_type="application/pdf",
                mongo_resource_id="res_dup_1",
                access_scope="public",
                moderation_approved=True,
                privacy_consent_granted=True,
            )
            assert outcome_2.job.id == outcome_1.job.id
            assert outcome_2.should_enqueue_background is False
            assert outcome_2.deduplicated_existing_job is True

        # Only ONE worker can claim the job atomically
        worker_a = ExtractionWorker(
            settings,
            session_factory=db_manager.session_factory,
            gemini_service=gemini_service,
            worker_id="worker-a",
        )
        worker_b = ExtractionWorker(
            settings,
            session_factory=db_manager.session_factory,
            gemini_service=gemini_service,
            worker_id="worker-b",
        )
        async with db_manager.session_factory() as s1:
            claimed_a = await worker_a.claim_job(s1, job_id=outcome_1.job.id)
        async with db_manager.session_factory() as s2:
            claimed_b = await worker_b.claim_job(s2, job_id=outcome_1.job.id)

        assert claimed_a is not None
        assert claimed_b is None
    finally:
        await db_manager.dispose()


async def test_daily_budget_exhaustion_blocks_gemini_call_and_health_stays_ok(tmp_path: Path):
    settings = _make_settings(
        tmp_path,
        db_name="budget_m3.db",
        gemini_daily_request_limit=5,
        gemini_enabled=False,  # Verify health still returns 200 when Gemini is disabled
    )
    app, _ = await _setup_app_and_db(settings)
    app.dependency_overrides[get_current_user] = lambda: _fake_user()
    pdf_bytes = _make_sample_pdf_bytes()

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            # Health still works when Gemini is disabled
            h = await client.get("/health")
            assert h.status_code == 200

            # Submission fails cleanly with 503 GEMINI_DISABLED
            r_dis = await client.post(
                "/api/v1/extraction/jobs",
                files={"file": ("doc.pdf", pdf_bytes, "application/pdf")},
                data={
                    "mongo_resource_id": "res_dis",
                    "access_scope": "public",
                    "moderation_approved": "true",
                    "privacy_consent_granted": "true",
                },
            )
            assert r_dis.status_code == 503
            assert r_dis.json()["detail"]["error_code"] == "GEMINI_DISABLED"

        # Enable Gemini & seed exhausted daily usage -> 429 BUDGET_EXHAUSTED
        settings_budget = _make_settings(tmp_path, db_name="budget_m3.db", gemini_daily_request_limit=5)
        transport = _FakeGeminiTransport(
            lambda _c, _k: SimpleNamespace(parsed=_sample_extraction_model(), usage_metadata=None)
        )
        app_budget = create_app(settings_override=settings_budget)
        app_budget.dependency_overrides[get_gemini_service] = lambda: GeminiExtractionService(
            settings_budget, transport=transport
        )
        app_budget.dependency_overrides[get_current_user] = lambda: _fake_user()

        assert db_manager.session_factory is not None
        async with db_manager.session_factory() as session:
            session.add(
                UsageMetric(
                    metric_date=datetime.now(timezone.utc).date(),
                    provider="gemini",
                    model_name="gemini-2.5-flash",
                    requests_count=5,
                )
            )
            await session.commit()

        async with AsyncClient(transport=ASGITransport(app=app_budget), base_url="http://testserver") as client_b:
            r_budget = await client_b.post(
                "/api/v1/extraction/jobs",
                files={"file": ("doc.pdf", pdf_bytes, "application/pdf")},
                data={
                    "mongo_resource_id": "res_budget",
                    "access_scope": "public",
                    "moderation_approved": "true",
                    "privacy_consent_granted": "true",
                },
            )
            assert r_budget.status_code == 429
            assert r_budget.json()["detail"]["error_code"] == "DAILY_REQUEST_BUDGET_EXHAUSTED"
            assert transport.calls == 0
    finally:
        await db_manager.dispose()


# ---------------------------------------------------------------------------
# 3. Hardening Tests: Concurrent Budget Reservation, Cache TTL & File Cleanup
# ---------------------------------------------------------------------------


async def test_concurrent_budget_reservations_cannot_exceed_daily_limit(tmp_path: Path):
    import asyncio

    from app.services.usage_service import QuotaBudgetExhaustedError, UsageBudgetService

    settings = _make_settings(
        tmp_path,
        db_name="concurrent_budget.db",
        gemini_daily_request_limit=1,
        gemini_monthly_request_limit=10,
    )
    await _setup_app_and_db(settings)
    usage = UsageBudgetService()

    try:
        assert db_manager.session_factory is not None

        async def _try_reserve():
            async with db_manager.session_factory() as s:
                return await usage.reserve_request_slot(
                    s, settings=settings, model_name="gemini-2.5-flash"
                )

        results = await asyncio.gather(_try_reserve(), _try_reserve(), return_exceptions=True)
        successes = [r for r in results if not isinstance(r, Exception)]
        failures = [r for r in results if isinstance(r, QuotaBudgetExhaustedError)]

        assert len(successes) == 1
        assert len(failures) == 1

        # Reconcile completed request -> requests_count must remain 1 (no double-counting)
        async with db_manager.session_factory() as s_rec:
            await usage.reconcile_reservation(
                s_rec,
                reservation=successes[0],
                settings=settings,
                success=True,
                input_tokens=120,
                output_tokens=80,
                pages_processed=1,
            )
            await s_rec.commit()

            row = (await s_rec.execute(select(UsageMetric))).scalar_one()
            assert row.requests_count == 1
            assert row.documents_processed == 1
            assert row.input_tokens == 120
            assert row.output_tokens == 80

            # Release test: reserving after raising limit and releasing decrements cleanly
            settings_2 = _make_settings(tmp_path, db_name="concurrent_budget.db", gemini_daily_request_limit=5)
            res2 = await usage.reserve_request_slot(
                s_rec, settings=settings_2, model_name="gemini-2.5-flash"
            )
            await usage.release_reservation(s_rec, reservation=res2)
            row_after = (await s_rec.execute(select(UsageMetric))).scalar_one()
            assert row_after.requests_count == 1
    finally:
        await db_manager.dispose()


async def test_failed_gemini_call_does_not_cache_and_expired_cache_is_purged(tmp_path: Path):
    from datetime import timedelta

    from app.services.cache_service import (
        ExtractionCacheService,
        build_version_tag,
        compute_extraction_cache_key,
    )

    settings = _make_settings(tmp_path, db_name="cache_hardening.db")
    bad_transport = _FakeGeminiTransport(
        lambda _c, _k: SimpleNamespace(parsed=None, text="not valid json", usage_metadata=None)
    )
    app, _ = await _setup_app_and_db(settings, transport=bad_transport)
    app.dependency_overrides[get_current_user] = lambda: _fake_user()
    pdf_bytes = _make_sample_pdf_bytes()

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            submit_bad = await client.post(
                "/api/v1/extraction/jobs",
                files={"file": ("bad.pdf", pdf_bytes, "application/pdf")},
                data={
                    "mongo_resource_id": "res_fail_nocache",
                    "access_scope": "public",
                    "moderation_approved": "true",
                    "privacy_consent_granted": "true",
                },
            )
            assert submit_bad.status_code == 202
            job_id = submit_bad.json()["job_id"]

            status_res = await client.get(f"/api/v1/extraction/jobs/{job_id}")
            assert status_res.json()["status"] == "failed"
            assert status_res.json()["error_code"] == "INVALID_GEMINI_RESPONSE"

        assert db_manager.session_factory is not None
        async with db_manager.session_factory() as session:
            assert (await session.execute(select(CacheEntry))).scalars().all() == []
            assert (await session.execute(select(ExtractionResult))).scalars().all() == []

            # Verify expired cache entries are enforced and purged
            cache_service = ExtractionCacheService()
            key = compute_extraction_cache_key(
                file_hash="b" * 64,
                gemini_model="gemini-2.5-flash",
                prompt_version="v1.0",
                schema_version="v1.0",
                max_output_tokens=8192,
            )
            ver = build_version_tag(
                gemini_model="gemini-2.5-flash", prompt_version="v1.0", schema_version="v1.0"
            )
            stored = await cache_service.store_result(
                session,
                result=ExtractionResult(
                    file_hash="b" * 64,
                    cache_key=key,
                    gemini_model="gemini-2.5-flash",
                    prompt_version="v1.0",
                    schema_version="v1.0",
                    mime_type="application/pdf",
                    file_size_bytes=100,
                    result_json=_sample_extraction_model("Expired").model_dump(mode="json"),
                ),
                version_tag=ver,
                ttl_days=1,
            )
            entry = (await session.execute(select(CacheEntry))).scalar_one()
            entry.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            await session.commit()

            assert stored is not None
            hit = await cache_service.get_cached_result(session, cache_key=key, version_tag=ver)
            assert hit is None
            await session.commit()
            assert (await session.execute(select(CacheEntry))).scalars().all() == []
    finally:
        await db_manager.dispose()


def test_official_transport_cleans_up_files_api_upload_on_error(monkeypatch):
    from app.services import gemini_service as gs

    deleted_names: list[str] = []

    class _FakeFiles:
        def upload(self, **_kwargs):
            return SimpleNamespace(name="files/temp_123")

        def delete(self, *, name: str):
            deleted_names.append(name)

    class _FakeModels:
        def generate_content(self, **_kwargs):
            raise RuntimeError("boom during generation")

    class _FakeClient:
        def __init__(self, **_kwargs):
            self.files = _FakeFiles()
            self.models = _FakeModels()

    monkeypatch.setattr(gs.genai, "Client", _FakeClient)

    transport = gs.OfficialGenAITransport()
    with pytest.raises(RuntimeError, match="boom during generation"):
        transport.generate_structured_extraction(
            api_key="fake-key",
            model="gemini-2.5-flash",
            file_bytes=b"%PDF-1.4\n" + b"x" * 2048,
            mime_type="application/pdf",
            max_output_tokens=1024,
            inline_max_bytes=100,  # Force Files API path
        )

    assert deleted_names == ["files/temp_123"]


async def test_cache_persists_across_fastapi_restart(tmp_path: Path):
    settings = _make_settings(tmp_path, db_name="restart_persist.db")
    pdf_bytes = _make_sample_pdf_bytes(pages=2)
    form_data = {
        "mongo_resource_id": "res_restart_1",
        "access_scope": "public",
        "moderation_approved": "true",
        "privacy_consent_granted": "true",
        "document_title": "Restart Persistence PDF",
    }

    # Boot App #1 -> process document and persist CacheEntry + ExtractionResult
    transport_1 = _FakeGeminiTransport(
        lambda _c, _k: SimpleNamespace(
            parsed=_sample_extraction_model("Persisted Across Restart"),
            usage_metadata=SimpleNamespace(
                prompt_token_count=150,
                candidates_token_count=90,
                total_token_count=240,
            ),
        )
    )
    app_1, _ = await _setup_app_and_db(settings, transport=transport_1)
    app_1.dependency_overrides[get_current_user] = lambda: _fake_user()

    async with AsyncClient(transport=ASGITransport(app=app_1), base_url="http://testserver") as client_1:
        r1 = await client_1.post(
            "/api/v1/extraction/jobs",
            files={"file": ("notes.pdf", pdf_bytes, "application/pdf")},
            data=form_data,
        )
        assert r1.status_code == 202
        assert transport_1.calls == 1

    assert db_manager.session_factory is not None
    async with db_manager.session_factory() as s_check:
        assert len((await s_check.execute(select(CacheEntry))).scalars().all()) == 1
        assert len((await s_check.execute(select(ExtractionResult))).scalars().all()) == 1

    # Simulate complete FastAPI stop / DB pool disposal
    await db_manager.dispose()

    # Boot brand-new App #2 against the same database file
    transport_2 = _FakeGeminiTransport(
        lambda _c, _k: (_ for _ in ()).throw(AssertionError("Gemini must not be called on cache hit"))
    )
    app_2 = create_app(settings_override=settings)
    db_manager.configure(settings)
    app_2.dependency_overrides[get_gemini_service] = lambda: GeminiExtractionService(
        settings, transport=transport_2
    )
    app_2.dependency_overrides[get_current_user] = lambda: _fake_user()

    try:
        async with AsyncClient(transport=ASGITransport(app=app_2), base_url="http://testserver") as client_2:
            r2 = await client_2.post(
                "/api/v1/extraction/jobs",
                files={"file": ("notes.pdf", pdf_bytes, "application/pdf")},
                data=form_data,
            )
            assert r2.status_code == 200
            body_2 = r2.json()
            assert body_2["status"] == "completed"
            assert body_2["cache_hit"] is True
            assert transport_2.calls == 0

            res_2 = await client_2.get(f"/api/v1/extraction/jobs/{body_2['job_id']}/result")
            assert res_2.status_code == 200
            assert res_2.json()["cache_hit"] is True
            assert res_2.json()["extraction"]["document_title"] == "Persisted Across Restart"
    finally:
        await db_manager.dispose()
