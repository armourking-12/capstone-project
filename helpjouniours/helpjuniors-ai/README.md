# HelpJuniors GraphRAG Backend (`helpjuniors-ai`)

Modular **FastAPI + SQLAlchemy 2 + Alembic + Neon PostgreSQL** backend powering HelpJuniors' academic document understanding, knowledge graph, hybrid retrieval, and grounded Q&A assistant.

## Current Status
- **Milestone 0**: Website & Cost Audit (Completed)
- **Milestone 1**: FastAPI Backend Foundation & Neon PostgreSQL (Completed)
- **Milestone 2**: Secure Clerk Authentication & Ownership Authorization (Completed)
- **Milestone 3**: Gemini-Powered Document Understanding, Caching & Budget Protection (Completed)
- **Milestone 4**: Document Intelligence Layer & Website Study AI Chatbot (Completed)

---

## Authentication Architecture (Milestone 2)

1. **Zero-Trust Clerk Session JWT Verification**:
   - Protected routes use `Depends(get_current_user)` ([app/api/dependencies/auth.py](app/api/dependencies/auth.py)), which requires `Authorization: Bearer <clerk-session-token>`.
   - Tokens are verified cryptographically (`RS256` by default) via `PyJWT[crypto]` against Clerk's official JWKS endpoint (`CLERK_JWKS_URL`) in [app/core/security.py](app/core/security.py).
   - Validated claims: signature, `alg` allowlist (rejects `none`/`HS*`), `iss` (`CLERK_ISSUER_URL`), `exp`, `nbf`, `iat`, `sub`, optional `aud` (`CLERK_AUTH_AUDIENCE`), and optional `azp` (`CLERK_AUTHORIZED_PARTIES`).
2. **In-Memory JWKS Caching & Key Rotation**:
   - Public signing keys are cached in memory (`JWKSCache`, default TTL 3600s) with `asyncio.Lock` to prevent repeated HTTP calls per request.
   - Encountering an unknown `kid` triggers a rate-limited JWKS refresh (minimum 10s cooldown) to support Clerk key rotation without enabling JWKS DoS.
   - No Redis, no extra database tables, and no database queries are used during JWT verification.
3. **Ownership & Access Authorization**:
   - [app/core/authorization.py](app/core/authorization.py) provides `is_resource_owner`, `assert_resource_owner`, and `authorize_resource_access`, comparing `owner_clerk_id` strictly against the verified JWT `sub` (`clerk_user_id`) via constant-time comparison.

---

## Environment Variables

Copy `.env.example` to `.env` inside `helpjuniors-ai/`:

```env
# GraphRAG PostgreSQL (strictly separate from the Next.js website's DATABASE_URL)
GRAPH_DATABASE_URL=postgresql://user:password@ep-your-graphrag-host-pooler.region.aws.neon.tech/neondb?sslmode=require

# Clerk Session JWT Verification
CLERK_AUTH_ENABLED=true
CLERK_ISSUER_URL=https://<your-clerk-domain>.clerk.accounts.dev
CLERK_JWKS_URL=https://<your-clerk-domain>.clerk.accounts.dev/.well-known/jwks.json
CLERK_AUTH_AUDIENCE=
CLERK_AUTHORIZED_PARTIES=http://localhost:3000,https://helpjuniours.store
```

*(In production, `CLERK_AUTH_ENABLED=true` and `https://` `CLERK_ISSUER_URL` + `CLERK_JWKS_URL` are strictly required at startup.)*

---

## Local Setup & Commands (Windows PowerShell)

### 1. Create Virtual Environment & Install Dependencies
```powershell
cd d:\ProjectHelpjunoiurs\helpjouniours\helpjuniors-ai
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

### 2. Run Database Migrations
```powershell
.\.venv\Scripts\Activate.ps1
alembic upgrade head
```

### 3. Run Locally
```powershell
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### 4. Test Endpoints in PowerShell
```powershell
# Public health endpoints
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/health/db

# Protected auth verification endpoint (returns 401 without token)
Invoke-RestMethod http://127.0.0.1:8000/api/v1/auth/me

# With a valid Clerk session token
$token = "<paste-clerk-session-jwt>"
Invoke-RestMethod http://127.0.0.1:8000/api/v1/auth/me -Headers @{ Authorization = "Bearer $token" }
```

### 5. Run Complete Test Suite
```powershell
.\.venv\Scripts\Activate.ps1
pytest -v
```

---

## Frontend Integration Plan (Next.js 16 + `@clerk/nextjs` v7)

No custom Clerk JWT template is required. Clerk's standard session JWT works out of the box:

- **From Client Components**:
  ```ts
  import { useAuth } from "@clerk/nextjs";

  const { getToken } = useAuth();
  const token = await getToken(); // Standard Clerk session JWT
  const res = await fetch(`${process.env.NEXT_PUBLIC_AI_API_URL}/api/v1/auth/me`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  ```
- **From Next.js Server Route Handlers (Recommended Proxy Pattern)**:
  ```ts
  import { auth } from "@clerk/nextjs/server";

  const { userId, getToken } = await auth();
  if (!userId) return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  const token = await getToken();
  ```
- **Handling Expired Sessions / `401` Responses**:
  Call `getToken({ skipCache: true })` once on `401` to refresh a freshly rotated Clerk session token; if still `401` or `getToken()` returns `null`, redirect the user to `/login`.

---

## Common Authentication Errors & Troubleshooting

| HTTP Code | Cause | Resolution |
| :--- | :--- | :--- |
| `401` | Missing `Authorization: Bearer <token>` header | Ensure `getToken()` returned a token and `Bearer ` prefix is included. |
| `401` | Token expired (`exp`) or issuer mismatch (`iss`) | Verify `CLERK_ISSUER_URL` matches your Clerk Frontend API domain (`https://...` without trailing slash). |
| `401` | Unauthorized `azp` origin | Add your frontend origin (e.g., `http://localhost:3000`) to `CLERK_AUTHORIZED_PARTIES`. |
| `503` | `CLERK_ISSUER_URL` / `CLERK_JWKS_URL` missing or JWKS unreachable | Check `.env` configuration and outbound HTTPS connectivity to Clerk's `.well-known/jwks.json`. |

---

## Security Considerations

- **Never log JWTs or `Authorization` headers**: [app/core/logging.py](app/core/logging.py) redacts `Bearer ...` and raw `eyJ...` JWT strings automatically.
- **No `CLERK_SECRET_KEY` needed in FastAPI**: FastAPI verifies tokens asymmetrically using Clerk's public JWKS keys.
- **No untrusted user IDs**: Protected handlers only use `current_user.clerk_user_id` derived from the verified `sub` claim.
- **Fail closed**: If JWKS cannot be fetched or auth config is incomplete, protected endpoints return `503` and never fall back to unauthenticated access.

---

## Milestone 4 — Document Intelligence & Study AI Chatbot

### Intelligence & Chat Endpoints (All Protected via Clerk JWT)
- `POST /api/v1/intelligence/jobs`: Generate or reuse normalized academic intelligence (`academic_documents`, `academic_subjects`, `academic_topics`, `academic_concepts`, `concept_relationships`, `academic_questions`, `document_concepts`, `question_concepts`) strictly from an existing Milestone 3 `extraction_result_id` / `extraction_job_id` without re-uploading PDFs.
- `GET /api/v1/intelligence/jobs/{job_id}` & `GET /api/v1/intelligence/jobs/{job_id}/result`
- `GET /api/v1/intelligence/documents/by-resource/{mongo_resource_id}`
- `GET /api/v1/intelligence/documents/{document_id}/knowledge`, `/concepts`, `/questions`
- `GET /api/v1/intelligence/concepts/{concept_id}`
- `POST /api/v1/chat/ask`: Grounded Study AI endpoint answering student questions with document citations, page numbers, related concepts, practice questions, and versioned caching (`academic_chat`).

### Next.js Website Chatbot Integration
- **BFF API Routes** (server-side proxy forwarding Clerk session JWTs):
  - `POST /api/ai/chat`: Authenticates the student, checks MongoDB resource approval, auto-indexes approved PDF/image resources once via Milestone 3 + 4 when needed, and queries `POST /api/v1/chat/ask`.
  - `GET / POST /api/ai/knowledge/[resourceId]`: Fetches or triggers Milestone 4 AI concepts and PYQ questions on `/resources/[id]`.
- **UI**:
  - Dedicated workspace: `/chat` (`src/app/(main)/chat/page.tsx`)
  - Global floating widget: `FloatingChatWidget` in `src/app/(main)/layout.tsx`
  - Resource detail actions: `"Ask Study AI"` & `"View AI Concepts & PYQs"` in `src/app/(main)/resources/[id]/ResourceDetailsClient.tsx`.
- **Optional Website Env Vars** (`.env.local` in website root):
  - `HELPJUNIORS_AI_URL=http://127.0.0.1:8000` (default)
  - `INTERNAL_API_SECRET=<must match helpjuniors-ai/.env in production>`
