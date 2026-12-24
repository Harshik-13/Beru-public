# REQUIREMENTS.md — Beru V1

## Functional Requirements

- **FR-01 Google OIDC Auth:** Passwordless Workspace sign-in (`openid email profile`), RS256 JWKS verification, `email_verified=true`, institutional `hd`, explicit single-pilot allowlist, unique `google_sub` identity key, server-side session revocation on logout.
- **FR-02 Portal Connection:** Direct HTTPS submission to `POST /api/v1/portal/connect`, verified identity check (`students.verified_roll_hash`) prior to Doctus login, Fernet encryption at rest, failed re-auth preserves existing valid credential, disconnect deletes credential while preserving snapshots.
- **FR-03 Attendance Sync:** Read-only Doctus sync, per-student lock preventing concurrent duplicate syncs, failed sync preserves last successful snapshot, manual sync trigger (`POST /api/v1/portal/sync`).
- **FR-04 Overall Dashboard:** Cached snapshot display (`auto_sync=False`) with exact percentage, attended/conducted, target, status (`above`, `at_target`, `below`, `unavailable`), safe bunks / recovery count, and sync freshness.
- **FR-05 Subject-Wise Attendance:** Individual subject status, counts, exact percentage, recovery/bunk count, optional monthly breakdown, sorted with below-target subjects first.
- **FR-06 Exact Calculator:** Deterministic `bunk`, `recovery`, and `what_if` calculations using unrounded `Decimal` math; `conducted == 0` reports `classes_needed: null` (unavailable).
- **FR-07 AI Attendance Assistant:** Read-only 6-tool allowlist, minimized backend context, no persistent conversation history, `503` isolation so LLM outages never affect dashboard or calculator.
- **FR-08 Student Data Isolation:** Every endpoint derives identity from `require_web_session` / `require_csrf`; never trusts client- or LLM-supplied student IDs.

## Non-Functional & Security Requirements

- **Single-instance V1:** `WEB_CONCURRENCY=1`, single container, managed PostgreSQL, HTTPS ingress.
- **No secret leakage:** `.env`, passwords, cookies, CSRF tokens, OAuth `code`/`state`, and DB URLs never appear in logs, Docker layers, validation errors, or browser storage.
- **Security headers:** `nosniff`, `DENY`, `no-referrer`, `Permissions-Policy`, CSP, and production HSTS.
- **Single-student boundary:** Do not enable multi-student portal onboarding until canonical portal identity verification replaces `protected_student_id`-only inspection.
