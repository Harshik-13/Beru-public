# Beru — College Attendance Companion (V1)

A calm, utility-first web app for college students to monitor attendance, inspect subject-wise records, calculate safe bunks / recovery classes, and ask natural-language attendance questions.

**Current Release:** **V1 — Attendance** (Private Alpha, responsive web app, single-pilot Google OIDC auth).  
*(Legacy Telegram/WhatsApp/Timetable code remains dormant in the repository with `TELEGRAM_ENABLED=false` for future versions.)*

> [!NOTE]
> **Security Notice — Partial Public Release:** For security and privacy reasons, this public repository does **not** include every part of the full implementation. Institution-specific college portal integration code (live login adapter, session handling, and HTML parser), production environment configuration, live deployment URLs, and pilot account data are intentionally omitted and maintained in a separate private repository. Placeholder stubs are included in `backend/app/integrations/portal/` to preserve the application architecture and contracts.

## Architecture

- **Frontend:** React 19, Vite 6, TypeScript, Tailwind CSS v4 (`frontend/`), built into `frontend/dist` and served statically by FastAPI with SPA fallback.
- **Backend:** Python 3.11+, FastAPI, SQLAlchemy 2.x (async), Alembic, Pydantic v2, PostgreSQL (`backend/app/`).
- **Authentication:** Google OpenID Connect (Authorization Code + PKCE `S256` + `state`/`nonce`), institutional `hd` check, single-pilot email allowlist, `google_sub`-keyed `app_users`, opaque SHA-256 `app_sessions`, and HKDF-derived CSRF tokens.
- **Deterministic Math:** All attendance percentages, safe bunks, required classes, and what-if simulations use exact unrounded `Decimal` math in `backend/app/intelligence/services/attendance_service.py`.
- **AI Assistant:** Strictly read-only, attendance-only 6-tool allowlist (`POST /api/v1/assistant/ask`) with minimized backend context and graceful `503` isolation.

## Local Development

```bash
# Backend
python -m venv .venv
.venv\Scripts\activate  # Windows
# source .venv/bin/activate  # macOS/Linux
pip install -e ".[dev]"
cp .env.example .env    # Fill in local DB and OAuth values (never commit .env)
alembic upgrade head
uvicorn app.main:app --app-dir backend --reload --workers 1

# Frontend (separate terminal)
cd frontend
npm install
npm run dev
```

## Verification

```bash
# Backend tests (offline deterministic suite)
pytest backend/tests -k "not live and not benchmark" -q

# Type checking
mypy backend/app/api/v1 backend/app/security/google_oidc.py backend/app/security/web_auth.py

# Frontend checks
cd frontend && npm run typecheck && npm run build
```

## Deployment

See [docs/DEPLOYMENT_V1.md](docs/DEPLOYMENT_V1.md) for the single-container `Dockerfile`, required production environment variables, reverse-proxy access-log redaction checklist, Guardrail 3 pilot identity provisioning, and post-deploy verification steps.

## Documentation

| Document | Purpose |
|---|---|
| [AGENTS.md](AGENTS.md) | Agent rules and conventions |
| [docs/PROJECT.md](docs/PROJECT.md) | V1 project identity and scope |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Current V1 system architecture |
| [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md) | V1 functional & security requirements |
| [docs/STATE.md](docs/STATE.md) | Current live implementation & verification state |
| [docs/DEPLOYMENT_V1.md](docs/DEPLOYMENT_V1.md) | Staging & pilot deployment guide |
| [docs/CHANGELOG.md](docs/CHANGELOG.md) | Engineering history |
| [docs/COMMITS.md](docs/COMMITS.md) | Git commit index |
| [docs/DOCUMENTATION_INDEX.md](docs/DOCUMENTATION_INDEX.md) | Documentation map |

## License

MIT
