# HelpJuniors GraphRAG Implementation Log

## Completed Milestones

### Milestone 0 — Existing Website Audit & Cost Report (Approved)
- Audited Next.js `16.2.9` codebase, Clerk auth (`src/proxy.ts`), MongoDB models (`Resource`, `PendingUpload`, `User`, `AuditLog`), dual storage (`Cloudinary` + Neon `document_files` BYTEA), and existing `/api/ai/extract` Gemini route.
- Documented integration risks (`upload/route.ts` auto-approval, Neon 1 GB free-tier contention, unauthenticated `/api/files/[id]`, Cloudinary `publicId` omission, missing `WEBHOOK_SECRET`, Vercel Hobby commercial restriction, privacy disclosure gap).
- Produced [milestone_0_architecture_cost_report.md](file:///C:/Users/vm967/.gemini/antigravity/brain/cad05f19-505f-4794-9372-c48fad903fd3/milestone_0_architecture_cost_report.md).

### Milestone 1 — Backend Foundation (Completed & Verified)
- Created `helpjuniors-ai/` FastAPI + SQLAlchemy 2 + Alembic foundation.
- Enforced strict isolation of `GRAPH_DATABASE_URL` (never reuses website's `DATABASE_URL`) and added startup URL/config validation without exposing credentials.
- Verified `pytest -v` (14/14 passed), live Neon PostgreSQL 18.7 (`neondb`) connectivity, `alembic upgrade head` (`0001_initial_foundation`), all 5 foundation tables, and live `/health`, `/health/db`, `/health/ready` (`200 OK`).

### Milestone 2 — Clerk Authentication (Completed & Verified)
- Added `PyJWT[crypto]` and `httpx` to `requirements.txt`.
- Added Clerk settings (`CLERK_AUTH_ENABLED`, `CLERK_ISSUER_URL`, `CLERK_JWKS_URL`, `CLERK_AUTH_AUDIENCE`, `CLERK_AUTHORIZED_PARTIES`, JWKS cache TTL/timeout, production validation) in `app/core/config.py`.
- Implemented async in-memory `JWKSCache` (with rotation refresh cooldown) and `ClerkJWTVerifier` in `app/core/security.py`, plus `eyJ...` JWT redaction in `app/core/logging.py`.
- Implemented reusable `get_current_user` / `get_optional_current_user` dependencies (`app/api/dependencies/auth.py`), ownership authorization helpers (`app/core/authorization.py`), and `GET /api/v1/auth/me` (`app/api/routes/auth.py`).
- Added comprehensive pytest suite in `app/tests/test_auth.py` and updated `README.md`.

### Milestone 3 — Gemini-Powered Document Understanding (Completed & Verified)
- Cleaned up Milestone 2 temporary `/api/dev-auth-test` route and local dev daemon processes.
- Added `google-genai`, `pypdf`, and `python-multipart` to `requirements.txt`.
- Added Milestone 3 Gemini configuration, timeout/retry settings, conservative daily/monthly request & token caps, and `GEMINI_ENABLED` toggle in `app/core/config.py` and `app/core/limits.py`.
- Added `extraction_results` table, `ExtractionJob` tracking columns + partial active-job uniqueness index (`uq_extraction_jobs_active_hash_cache`), and `UsageMetric.estimated_cost_usd` in `migrations/versions/0002_milestone3_extraction_results.py`.
- Implemented strict Pydantic `DocumentExtractionResult` schemas (`app/schemas/extraction.py`), magic-byte/PDF validator (`app/services/document_validator.py`), PostgreSQL cache (`app/services/cache_service.py`), budget/usage service (`app/services/usage_service.py`), `google-genai` extraction service with exponential backoff + `Retry-After` (`app/services/gemini_service.py`), idempotent pipeline (`app/services/extraction_pipeline.py`), local worker (`app/workers/extraction_worker.py`), and `/api/v1/extraction/*` routes (`app/api/routes/extraction.py`).
- Added comprehensive mocked Gemini tests in `app/tests/test_extraction.py`, hardened atomic budget reservations (`reserve_request_slot` / `reconcile_reservation` / `release_reservation` using `pg_advisory_xact_lock` + `FOR UPDATE`), expired cache self-cleanup, Files API `finally` deletion tests, and cache restart persistence test (`40` tests passing). Verified live Neon `pg_advisory_xact_lock` mutual exclusion across separate connections (`0` rows mutated).
- Verified live Gemini (`gemini-2.5-flash`, `google-genai` `1.75.0`) end-to-end extraction on a 1-page synthetic academic PDF via `POST /api/v1/extraction/jobs` (`202` -> `completed`, Pydantic validated, Files API upload & cleanup `0` leftover files, Neon `extraction_results`/`cache_entries`/`usage_metrics` persisted: `500` input / `667` output / `1727` total tokens, `15743` ms) and confirmed identical PDF resubmission hit cache (`200`, `cache_hit=True`, `0` additional Gemini calls, `requests_count` stayed `1`, `cache_hits` incremented to `1`).

### Milestone 4 — Document Intelligence Layer & Website Chatbot (Completed & Verified)
- Created 8 normalized tables in `app/models/intelligence.py` and additive migration `0003_milestone4_intelligence` (`academic_subjects`, `academic_documents`, `academic_topics`, `academic_concepts`, `concept_relationships`, `academic_questions`, `document_concepts`, `question_concepts`), plus `ExtractionJob.job_type` isolation and `ExtractionWorker.claim_job` filter (`job_type == "extraction"`).
- Implemented strict Pydantic v2 validation schemas (`app/schemas/intelligence.py`), deterministic non-stemming normalization (`app/services/normalization_service.py`), and transactional conflict-safe idempotent persistence (`app/services/intelligence_persistence.py`).
- Implemented text-only Gemini intelligence extraction reusing Milestone 3 `ExtractionResult` payloads, versioned `"document_intelligence"` caching, strict Clerk/ownership/moderation checks, and atomic `UsageBudgetService` quotas (`app/services/intelligence_gemini_service.py`, `app/services/intelligence_pipeline.py`, `app/services/intelligence_query_service.py`).
- Added authenticated routes in `app/api/routes/intelligence.py` (`/api/v1/intelligence/*`) and grounded Study AI chatbot (`app/services/chatbot_service.py`, `app/api/routes/chat.py`, `POST /api/v1/chat/ask`) with `"academic_chat"` caching.
- Applied additive migration `0003_milestone4_intelligence` on Neon PostgreSQL (`0002 -> 0003`, preserving existing `extraction_results` and `document_files`) and verified live Gemini 2.5 Flash end-to-end intelligence extraction + cache hit + grounded Study AI chat + chat cache hit.
- Connected the Next.js 16.2.9 website via server-side BFF proxies (`src/lib/ai-backend.ts`, `/api/ai/chat`, `/api/ai/knowledge/[resourceId]`), reusable `StudyChatbot` & `FloatingChatWidget`, dedicated `/chat` workspace, navbar link, and `/resources/[id]` `"Ask Study AI"` / `"View AI Concepts & PYQs"` controls; verified full production `next build`.

## Pending Milestones
- Milestone 5 — Hybrid GraphRAG / Vector & Graph Retrieval Optimization (optional future scale)
