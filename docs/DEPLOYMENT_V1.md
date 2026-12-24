# Beru V1 — Staging & Pilot Deployment Guide

## Architecture
Single-container modular monolith targeting **Google Cloud Run (`asia-south1`, Mumbai — Tier 1)** + **Aiven Free PostgreSQL (`free-1-1gb`)**:
- **Frontend:** React 19 + Vite 6 + TypeScript built into `frontend/dist`, served statically by FastAPI with SPA fallback.
- **Backend:** FastAPI + single Uvicorn worker (`--workers 1 --no-access-log`).
- **Database:** Managed PostgreSQL (`pool_size=2`, `max_overflow=3`, `pool_pre_ping=True`, `pool_recycle=1800`, `pool_timeout=15`, migration head `c6d7e8f9a0b1`). Verify Aiven Free's actual allocated region in the provisioning API/console before assuming co-location.
- **Cross-Revision Concurrency & Rate Limits:** PostgreSQL-backed `portal_sync_state` (fenced UUID leases with heartbeat renewal and sanitized error codes) and `rate_limit_buckets` (atomic counters with HMAC IP pseudonyms, failing closed with `503` on DB outage). Zero DB connections held during Doctus HTTP calls.
- **Migrations:** Release-time **Cloud Run Job** running `python backend/scripts/migrate.py` (never on container startup).
- **Estimated Pilot Budget:** ~**\$0.25/month** (estimate only, **not** a guaranteed billing cap — configure GCP billing alerts).
- **Disabled in V1:** Telegram (`TELEGRAM_ENABLED=false`), Briefing scheduler, LLM fallback (`LLM_FALLBACK_ENABLED=false`).

## Separate Database Privileges (Recommended)
- **`MIGRATION_DATABASE_URL`** (Cloud Run Migration Job only): DDL-privileged role used by `backend/scripts/migrate.py` (`alembic upgrade head`).
- **`DATABASE_URL`** (Cloud Run Service runtime): Least-privilege DML role (`SELECT`, `INSERT`, `UPDATE`, `DELETE` on application tables; no `CREATE`/`ALTER`/`DROP`).
- `migrations/env.py` prefers `MIGRATION_DATABASE_URL` over `DATABASE_URL` and translates `sslmode` for `asyncpg`.

## Release-Time Migration Job (Cloud Run)
```sh
gcloud run jobs execute beru-migrate --region asia-south1 --wait
```
*(Job command: `python backend/scripts/migrate.py`, single task, secret `MIGRATION_DATABASE_URL` only. Run before shifting traffic to a new Cloud Run revision.)*

## Build (`linux/amd64`)
```sh
docker build --platform linux/amd64 -t asia-south1-docker.pkg.dev/<PROJECT_ID>/beru/app:<TAG> .
```
*(OCR/PDF deps are isolated in `pyproject.toml` `[project.optional-dependencies].ocr` and are not installed in the V1 image.)*

## Required Environment Variables (Inject via Platform Secrets — NEVER Commit or Bake into Docker)

| Variable | Value / Requirement |
|---|---|
| `APP_ENV` | `production` |
| `APP_PUBLIC_ORIGIN` | Exact HTTPS origin (e.g. `https://beru-staging.example.com`) — no trailing slash |
| `WEB_CONCURRENCY` | `1` (strictly enforced by startup guard & entrypoint) |
| `DATABASE_URL` | Managed PostgreSQL URL (`postgres://` / `postgresql://` normalized to `postgresql+asyncpg://`) |
| `DB_ECHO` | `false` |
| `SECRET_KEY` | CSPRNG secret (`>= 32` chars) used for session/CSRF/OIDC transaction sealing |
| `PORTAL_SYNC_ENABLED` | `true` |
| `PORTAL_CREDENTIAL_ENCRYPTION_KEY` | Valid Fernet key (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) |
| `PORTAL_IDENTITY_HMAC_KEY` | CSPRNG secret (`>= 32` chars) used for `students.verified_roll_hash` |
| `GOOGLE_CLIENT_ID` | Google Cloud OAuth 2.0 Web Client ID |
| `GOOGLE_CLIENT_SECRET` | Google Cloud OAuth 2.0 Web Client Secret |
| `GOOGLE_REDIRECT_URI` | `https://<public-host>/api/v1/auth/google/callback` (must match Google Cloud Console exactly) |
| `GOOGLE_ALLOWED_HD` | Institutional domain (e.g. `vnrvjiet.in`) |
| `GOOGLE_PILOT_ALLOWED_EMAIL` | Single explicitly approved pilot Google Workspace email |
| `LLM_PROVIDER` | Single provider (e.g. `groq`, `openrouter`, `openai`) |
| `LLM_MODEL` | Configured model identifier |
| `LLM_API_KEY` | Provider API key |
| `LLM_FALLBACK_ENABLED` | `false` |
| `TELEGRAM_ENABLED` | `false` |
| `FORWARDED_ALLOW_IPS` | Restrict to your reverse proxy / load balancer IP(s) |

## Reverse-Proxy & Hosting Access-Log Checklist (Mandatory)
- **Never log query strings** on `/api/v1/auth/google/callback` (`code`, `state`, `error`). Log path only (or strip query strings at the proxy/CDN layer).
- **Never log HTTP request bodies** on `POST /api/v1/portal/connect` (contains roll number and password).
- **Never log `Cookie`, `Set-Cookie`, or `X-CSRF-Token` headers.**
- Keep Uvicorn `--no-access-log` enabled; Beru's `safe_access_log_middleware` logs route templates only.
- Enforce **HTTPS-only** with HTTP → HTTPS redirect at the ingress/proxy.

## Pilot Identity Provisioning (Guardrail 3)
1. Provision the pilot Beru user (passwordless, Google `sub` unbound initially):
   ```sh
   python backend/scripts/manage_pilot_user.py provision --email <approved-email> --name "<Student Name>"
   ```
2. Independently verify the pilot student's Doctus account ownership outside Beru, then populate `students.verified_roll_hash` using `HMAC-SHA256(roll_number.strip().upper(), PORTAL_IDENTITY_HMAC_KEY)`.
3. **Do NOT reuse** any legacy Telegram-created `portal_credentials` row (`binding_trust_level='legacy_unverified'`).
4. **Limitation:** Doctus currently exposes `protected_student_id` rather than a canonical roll number. Keep V1 restricted to the single independently verified pilot account — do **not** claim multi-student portal identity verification.

## Post-Deploy Staging Verification Checklist
1. `GET /health` → `200 {"status": "ok"}` and `GET /ready` → `200 {"status": "ready"}`.
2. Confirm response headers include `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Content-Security-Policy`, and `Strict-Transport-Security`.
3. Browser verification:
   - Google OIDC sign-in with approved VNR account (and confirm non-allowlisted account is rejected).
   - Reload persistence on `/dashboard`, `/subjects`, `/calculator`, `/assistant`, `/settings`, and clean `Log Out` revoking session.
   - Connect Doctus portal and verify numbers match Doctus.
   - Manual `Sync now`, calculator edge cases, AI assistant query + `503` failure isolation.
   - Portal `Disconnect` (snapshot preserved, credential removed).
4. Inspect staging platform logs to confirm zero OAuth `code`/`state`, cookies, passwords, or roll numbers appear.
