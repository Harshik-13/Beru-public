# ARCHITECTURE.md — Beru V1

## Overview

Beru V1 is a **single-container modular monolith** serving both the compiled React SPA and the FastAPI backend over HTTPS, backed by one managed PostgreSQL database and one Uvicorn worker (`WEB_CONCURRENCY=1`).

```text
Browser (React 19 + Vite + TypeScript + Tailwind v4)
  │  HTTPS (HttpOnly session cookie + in-memory X-CSRF-Token + Origin check)
  ▼
FastAPI (backend/app/main.py, single Uvicorn worker, --no-access-log)
  ├── security_headers_middleware  (nosniff, DENY, no-referrer, CSP, prod HSTS)
  ├── safe_access_log_middleware   (route template only; never query/body/headers)
  ├── /health & /ready             (liveness & PostgreSQL SELECT 1 readiness)
  ├── /api/v1/auth/*               (Google OIDC PKCE + state/nonce, /me, /logout)
  ├── /api/v1/portal/*             (status, connect, sync, disconnect)
  ├── /api/v1/attendance/*         (dashboard, subject detail, calculate, target)
  ├── /api/v1/assistant/ask        (6 read-only in-memory attendance tools)
  └── /*                           (SPA static assets & index.html fallback)
        │
        ├── PostgreSQL (SQLAlchemy 2.x async + Alembic head b5c6d7e8f9a0)
        │     ├── app_users (unique google_sub, NO password column)
        │     ├── app_sessions (SHA-256 token_hash & csrf_token_hash)
        │     ├── students (verified_roll_hash, attendance_target)
        │     ├── portal_credentials (Fernet-encrypted, binding_trust_level)
        │     ├── attendance_snapshots & subject_attendance
        │     └── audit_events
        ├── Doctus Portal Adapter (HTTPS-only, follow_redirects=False)
        └── Single LLM Provider (OpenAI-compatible; fallback disabled in V1)
```

## Key Security Boundaries

- **Google OIDC (`backend/app/security/google_oidc.py`, `backend/app/api/v1/auth.py`):** RS256 JWKS verification, `iss`/`aud`/`exp`/`iat`/`nonce`, `email_verified=true`, `hd == GOOGLE_ALLOWED_HD`, single-pilot allowlist, atomic `google_sub` binding, `__Host-` transaction cookie (`Path=/` in production), ASCII check before `hmac.compare_digest`.
- **Sessions & CSRF (`backend/app/security/web_auth.py`):** Opaque random session token hashed with SHA-256 in PostgreSQL; CSRF token deterministically derived via HKDF-HMAC on `GET /api/v1/auth/me` (never reversing the stored hash); `require_csrf` verifies exact `Origin` + constant-time `SHA-256(X-CSRF-Token)`.
- **Portal Isolation (`backend/app/api/v1/portal.py`, `sync_service.py`):** Guardrail 3 enforces `HMAC-SHA256(roll_number)` against `students.verified_roll_hash` before touching Doctus; read DB transaction is committed before external HTTP calls; failed re-auth preserves existing valid credentials; single login reused for initial sync; global `RequestValidationError` returns static `400 INVALID_INPUT` (never echoes passwords).
- **Logging (`backend/app/core/structured_logging.py`):** Structured JSON allowlist via `log_event()`, `SecretRedactionFilter` scrubbing messages **and formatted exception tracebacks** (`CWE-532`), library logger clamps (`httpx`, `httpcore`, `aiohttp`, `sqlalchemy.engine` → `WARNING`).
- **Assistant Boundary (`backend/app/api/v1/assistant.py`):** Read-only 6-tool allowlist executed in memory with exact `Decimal` helpers; read DB transaction committed before LLM call; `yield`/`finally` provider cleanup on every exit; startup/runtime errors mapped to `503 ASSISTANT_UNAVAILABLE`; best-effort `redact_secrets()` on user question (regex cannot guarantee absolute detection).
- **Database (`backend/app/core/database.py`):** `normalize_database_url_and_connect_args()` converts `postgres://`/`postgresql://` to `postgresql+asyncpg://` and translates `sslmode` into `connect_args["ssl"]`.

## Dormant Legacy Code

`backend/app/telegram/`, `backend/app/whatsapp/`, and `backend/app/workers/` remain in the repository untouched (beyond the surgical `bot_adapter.py` log/token scrub) with `TELEGRAM_ENABLED=false`. They are not started in V1.
