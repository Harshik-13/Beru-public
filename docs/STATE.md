# STATE.md — Beru

## Current State

- **Last updated:** 2026-12-22
- **Current commit:** public release snapshot (live deployment details omitted)
- **Current branch:** main

## Overall Project Status

**Beru V1 — Attendance (Private Alpha, Responsive Web App, Google OIDC)** is configured for single-worker Docker deployment backed by managed PostgreSQL (`sslmode=require`). All Alembic migrations through `d7e8f9a0b1c2` are included in the repository. Live deployment URLs, database instance names, and pilot cohort emails/roll numbers are kept out of git. Assistant accuracy upgrades (`d2f0100`), Groq `400` nullable tool-schema fix (`5aff2be`), and structured `DialogueState` slot memory (~25 tokens, `4bf279b`) are included. Telegram remains disabled (`TELEGRAM_ENABLED=false`).

## IMPLEMENTED

- **Subject Code-to-Name Aliases, Shortform Matching & AI Response Formatting** (`backend/app/models/subject_alias.py`, `backend/app/repositories/subject_alias.py`, `migrations/versions/d7e8f9a0b1c2_add_subject_aliases.py`, `backend/app/integrations/portal/subject_catalog.py`, `backend/app/integrations/portal/subject_catalog_vnr.json`, `backend/app/api/v1/attendance.py`, `backend/app/api/v1/assistant.py`, `frontend/src/components/RichText.tsx`, `frontend/src/components/SubjectNamingBanner.tsx`, `frontend/src/pages/{AssistantPage,SubjectsPage,SubjectDetailPage}.tsx`, `frontend/src/lib/{api,types}.ts`, `backend/tests/test_subject_aliases_and_matching.py`):
  - **Per-student `subject_aliases` table (`d7e8f9a0b1c2`, off `c6d7e8f9a0b1`):** Unique `(student_id, subject_code)`, survives every Doctus resync, zero cross-student sharing.
  - **Resolution precedence:** `confirmed` alias → curated static VNR catalog (`subject_catalog_vnr.json`) → portal name (never literal `"None"`) → raw `subject_code`.
  - **Suggest → Confirm API:** `PUT /api/v1/attendance/subjects/{subject_code}/alias` (`require_csrf`) and `POST /api/v1/attendance/subjects/suggest-names` (rate-limited `5/60s`, bare codes only sent to LLM, filters hallucinated keys, never mutates DB).
  - **Assistant subject-query hardening:** Fixed `str(None) == "None"` bug; added `list_subjects` tool (7-tool read-only allowlist); added non-identifying Turn 1 `code: name` directory; hardened `_match_subject` with alphanumeric normalization, shortword synonyms (`maths`, `algo`, `lab`), compound acronyms (`DBMS`, `OS`, `DAA`, `dbms lab`), theory+lab ambiguity metrics, and `available_subjects` inside `subject_not_found`.
  - **AI response formatting:** Updated `_SYSTEM_PROMPT` to request plain concise text without Markdown symbols; added zero-dependency XSS-safe `RichText.tsx` renderer (pure JSX, no `dangerouslySetInnerHTML`) and friendly `ToolResultCard` error/chip rendering in `AssistantPage.tsx`.
  - **UI:** `SubjectNamingBanner.tsx` on `SubjectsPage` ("Suggest names" + editable inputs + Confirm); inline Edit name toggle on `SubjectDetailPage`.
  - **Status:** `IMPLEMENTED`, `TESTED` (`14/14` targeted backend tests pass across M3/M4/aliases; `vite build` clean `330.92 kB`). Migration `d7e8f9a0b1c2` is applied at release time via `backend/scripts/migrate.py`.

- **V1 MVP Milestone 6 — Container Packaging, SPA Serving & Security Headers** (`Dockerfile`, `.dockerignore`, `backend/scripts/docker-entrypoint.sh`, `backend/app/api/health.py`, `backend/app/main.py`, `docs/DEPLOYMENT_V1.md`, `backend/tests/test_milestone6_packaging_and_headers.py`):
  - **Multi-stage `Dockerfile` & `.dockerignore`:** Node 22 builds `frontend/dist`; Python 3.11-slim runs as non-root `beru` user, excludes `.env`/secrets/`baileys_sessions`/`brain`/`storage`/`timetablepdf`/tests, defaults `WEB_CONCURRENCY=1`, `TELEGRAM_ENABLED=false`, `DB_ECHO=false`.
  - **Production Entrypoint (`backend/scripts/docker-entrypoint.sh`):** Enforces `WEB_CONCURRENCY=1`, runs `alembic upgrade head`, starts single-worker Uvicorn with `--no-access-log --proxy-headers`.
  - **Security Headers & SPA Fallback (`backend/app/main.py`):** Added `security_headers_middleware` (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Content-Security-Policy`, and `Strict-Transport-Security` when `app_env=production`). Serves `frontend/dist/assets` and SPA `index.html` with `Cache-Control: no-store` and `Path.resolve().is_relative_to(...)` traversal guard without intercepting `/api/*`, `/health`, `/ready`, `/docs`, `/openapi.json`.
  - **Liveness & Readiness (`backend/app/api/health.py`):** Preserved `GET /health`; added `GET /ready` running `SELECT 1` (returns `503 {"status": "not_ready"}` on failure without leaking DB details).
  - **Status:** `IMPLEMENTED`, `TESTED` (`3/3` Milestone 6 tests pass; full suite **`527 passed, 15 deselected, 10 warnings`** after M1–M6 CodeRabbit fixes & V1 repo cleanup; `mypy` clean on all 6 modified backend modules; frontend `tsc --noEmit` **0 errors** & `vite build` **2.73s** after removing `preview.ts`). Docker build `BLOCKED` locally (`docker` not installed). Staging deploy & live browser verification `NOT VERIFIED` (requires hosting target, managed PostgreSQL, Google OAuth credentials, LLM key, and pilot `verified_roll_hash`).

## IMPLEMENTED

- **V1 MVP Milestone 5 — Responsive Web Frontend** (`frontend/` — React 19 + Vite 6 + TypeScript + Tailwind CSS v4 + `lucide-react`):
  - **Design Tokens (`frontend/src/index.css`):** Translated directly from Stitch `DESIGN.md` (Warm Ivory `#FCF9F5`, burnt terracotta `#973319`/`#B84A2E`, olive-teal `#2B685A`, semantic success/warning/error, flat 1px `#E2DCD5` borders, `Alata` / `Commissioner` / `Red Hat Mono`).
  - **Typed API Client & Auth (`frontend/src/lib/{types,api,auth,format}.ts`):** `credentials: "include"`, `cache: "no-store"`, in-memory `X-CSRF-Token` (zero `localStorage`/`sessionStorage`/`dangerouslySetInnerHTML`).
  - **Shared Shell (`frontend/src/components/{AppShell,StatusBadge,ProgressBar}.tsx`):** Mobile-first bottom navigation (`Dashboard`, `Subjects`, `Calculator`, `Assistant`, `Settings`) + desktop left sidebar.
  - **6 MVP Screens (`frontend/src/pages/`):** `LoginPage`, `DashboardPage` (Option B: Gemini-inspired inline prompt bar + 3 quick chips + Overall card + vertically scrollable `max-h-[312px]` subject cards with subtle bottom fade), `SubjectsPage`, `SubjectDetailPage`, `CalculatorPage` (Safe bunks / Classes needed / What-if), `AssistantPage` (auto-submits `?q=`, grounded tool cards, graceful 503 state), `SettingsPage` (Google account, isolated Doctus connect/reconnect clearing password immediately, disconnect, target editor, logout).
  - **Status:** `IMPLEMENTED` (`tsc --noEmit` clean, `vite build` succeeded in 2.15s: `dist/assets/index-*.js` 318.57 kB / 96.01 kB gzip). Not yet visually rendered against a live backend / browser smoke-tested.

- **V1 MVP Milestone 4 — Minimal Attendance-Only AI Assistant API** (`app/api/v1/assistant.py`, `app/main.py`, `backend/tests/test_milestone4_assistant_api.py`):
  - `POST /api/v1/assistant/ask` protected by `require_csrf`, rate-limited (`20 req / 60s / student`), zero persistent conversation history, `Cache-Control: no-store`.
  - Strictly read-only, attendance-only 6-tool in-memory allowlist: `get_overall_attendance`, `get_subject_attendance`, `list_subjects_below_target`, `calculate_safe_bunks`, `calculate_required_classes`, `simulate_what_if`. Reuses exact `Decimal` helpers (`exact_is_below_target`, `exact_safe_bunks`, `calculate_recovery`, `simulate_absence`). Zero timetable, briefing, portal sync/connect, or mutation tools.
  - Strict data minimization: ONLY non-identifying counts/percentages/subject names leave the backend. Never sends `student_id`, `user_id`, `email`, `roll_number`, `token_hash`, `csrf_token_hash`, passwords, cookies, or raw HTML/JSON.
  - Read DB transaction committed before external LLM call; single configured provider closed in `finally`. Missing snapshot returns cleanly without calling LLM; any provider error returns HTTP `503 ASSISTANT_UNAVAILABLE` with static message without affecting dashboard or calculator.
  - **Status:** `IMPLEMENTED`, `TESTED` (`3 passed in 0.09s`, `mypy` clean on `assistant.py`). Not yet runtime-verified against live LLM provider.

- **V1 MVP Milestone 3 — Portal Connection & Attendance API** (`app/api/v1/portal.py`, `app/api/v1/attendance.py`, `app/integrations/portal/credential_store.py`, `app/integrations/portal/sync_service.py`, `app/security/audit.py`, `app/main.py`, `backend/tests/test_milestone3_portal_and_attendance_api.py`):
  - **Portal API (`app/api/v1/portal.py`):** `GET /api/v1/portal/status`, `POST /api/v1/portal/connect` (Guardrail 3 enforces `HMAC-SHA256(roll_number)` match against `students.verified_roll_hash` before any Doctus call; `RateLimiter`; closes read transaction before Doctus HTTP; preserves existing valid credentials on failed re-auth; single Doctus login reused for initial sync; persists `binding_trust_level="verified"`), `POST /api/v1/portal/sync` (`409 SYNC_IN_PROGRESS` on concurrent sync), `POST /api/v1/portal/disconnect` (deletes credential, preserves snapshots).
  - **Attendance API (`app/api/v1/attendance.py`):** `GET /api/v1/attendance/dashboard` (`auto_sync=False`), `GET /api/v1/attendance/subjects/{subject_code}`, `POST /api/v1/attendance/calculate` (`bunk` | `recovery` | `what_if`, pure `Decimal` math, zero LLM/timetable), `PUT /api/v1/attendance/target`.
  - **Validation Error Hardening (`app/main.py`):** Global `RequestValidationError` handler returns static `400 {"detail": {"error_code": "INVALID_INPUT"}}` so raw `password` values are never echoed in 422 responses.
  - **Sync Service Single-Instance Tracking & Re-entrant Task Lock (`app/integrations/portal/sync_service.py`):** Added module-level single-instance sync status helpers (`is_student_syncing`, `get_last_sync_error`, `mark_student_syncing`, `set_last_sync_error`), `sync_attendance_with_session()`, `CredentialDecryptionError` → `RECONNECT_REQUIRED`, and `ContextVar`-backed task-re-entrant `portal_sync:{student_id}` locking in `get_or_sync_attendance()`/`sync_attendance()` so existing mocked callers and live sync both work without deadlock. Preserved static redirect diagnostic notice (`"College portal session was redirected; checking authentication."`) without leaking raw exception text.
  - **Audit & Store:** Added `log_portal_connected`, `log_portal_disconnected`, `log_portal_auth_failed`, `log_portal_identity_mismatch` in `app/security/audit.py`; `save_credential()` accepts and upserts `binding_trust_level` (default `"legacy_unverified"`).
  - **Status:** `IMPLEMENTED`, `TESTED` (Milestone 3 targeted: `3 passed`; `test_portal_sync_and_freshness.py` + Milestone 3: `21 passed`; `mypy` clean on `portal.py`, `attendance.py`, `credential_store.py`, `audit.py`). Full suite note: initial run had `3 failed, 509 passed` in `test_portal_sync_and_freshness.py`, all 3 now resolved and re-verified (`21 passed`); full suite re-run not repeated after that fix. Not yet runtime-verified against live Doctus.

- **V1 MVP Milestone 2 — Minimal DB Migration & Google OIDC Web Auth** (`migrations/versions/b5c6d7e8f9a0_v1_mvp_google_oidc_auth.py`, `app/models/{app_user,app_session,student,portal_credential,audit_event}.py`, `app/repositories/{app_user,app_session}.py`, `app/security/{google_oidc,web_auth,audit}.py`, `app/api/v1/auth.py`, `app/main.py`, `backend/scripts/manage_pilot_user.py`, `backend/tests/test_milestone2_google_oidc_auth.py`):
  - **Minimal Schema Migration (`b5c6d7e8f9a0`, off `a4b5c6d7e8f9`):** Created `app_users` (Google `sub`-keyed, `CHECK (status != 'active' OR google_sub IS NOT NULL)`, zero password column) and `app_sessions` (opaque SHA-256 `token_hash` & `csrf_token_hash`, `revoked_at`); added `students.verified_roll_hash`, `portal_credentials.binding_trust_level` (`legacy_unverified` default), and `fk_portal_credentials_student_id` (`ON DELETE CASCADE`). Verified `upgrade → downgrade → upgrade` round-trip and existing `1` `portal_credentials` row preserved as `legacy_unverified`.
  - **Google OIDC Client (`PyJWT[crypto]`):** Backend-controlled Authorization Code flow with CSPRNG `state`, `nonce`, and PKCE `S256` sealed in HKDF-derived Fernet cookie; minimal scopes (`openid email profile`); RS256 signature verified against cached Google JWKS; validates `iss`, `aud`, `exp`, `iat`, `nonce`, `email_verified is True`, `hd == google_allowed_hd`, and non-empty `sub`. Google access/refresh tokens discarded immediately.
  - **Explicit Single-Account Allowlist & `sub` Binding:** First login atomically binds `google_sub` only when `email_normalized` matches `google_pilot_allowed_email` and row is `pending_google_bind` with `google_sub IS NULL`. Subsequent logins resolve strictly by `google_sub`. Zero email-only auto-linking.
  - **Guardrail 1 (CSRF Issuance):** `derive_csrf_token(session_id, token_hash, secret_key)` recomputes CSRF token deterministically via HKDF-HMAC on `GET /api/v1/auth/me` (never reverses stored hash); `require_csrf` enforces exact `Origin` + constant-time `SHA-256(X-CSRF-Token)` match.
  - **Guardrail 2 (No OAuth Param Logging):** `safe_access_log_middleware` mounted on FastAPI app (route template only); callback `code`, `state`, `nonce`, and `id_token` never logged.
  - **No-Password Pilot CLI:** `backend/scripts/manage_pilot_user.py` (`provision`, `disable`, `unbind-google`).
  - **Status:** `IMPLEMENTED`, `TESTED` (`509 passed, 15 deselected, 10 warnings`, `mypy` clean on all 7 new/auth modules). Not yet live-verified against Google Cloud OAuth credentials.

- **V1 MVP Milestone 1 — Mandatory Security & Exact Math Hardening** (`app/core/structured_logging.py`, `app/core/config.py`, `app/core/database.py`, `app/main.py`, `app/intelligence/providers/*`, `app/intelligence/models/context.py`, `app/intelligence/services/conversation.py`, `app/intelligence/services/attendance_service.py`, `app/intelligence/tools/attendance_tools.py`, `app/integrations/portal/doctus.py`, `app/integrations/portal/credential_store.py`, `app/integrations/portal/onboarding_service.py`, `app/telegram/bot_adapter.py`, `backend/tests/test_milestone1_security_and_math.py`):
  - **Structured Allowlisted Logging (`F-09`, `F-10`):** Added `log_event()` (JSON allowlist), `SecretRedactionFilter` (scrubbing tokens, `Bearer`, `studentId`, OAuth `code`/`state`/`nonce`/`id_token`, `password`/`csrf_token`), library logger clamps (`httpx`, `httpcore`, `aiohttp`, `sqlalchemy.engine` → `WARNING`), and `safe_access_log_middleware` (route template only, never query strings/bodies/headers).
  - **Config & DB Hardening (`F-07`, `F-08`, `F-09`):** Defaulted `db_echo=False` (replacing `echo=app_env == "development"`), added `normalize_database_url()` for `postgres://`/`postgresql://` → `postgresql+asyncpg://`, added `validate_security_config()` (single-worker guard, HTTPS enforcement, Fernet + HMAC key checks when `portal_sync_enabled=True`, production `SECRET_KEY` check), and defaulted `telegram_enabled=False` and `llm_fallback_enabled=False`.
  - **LLM Provider Hardening (`F-05`, `F-09`):** Disabled fallback provider by default in V1; when enabled, refuses primary key reuse across distinct hosts and narrows `_should_fallback()` to retryable errors only (excludes HTTP 4xx except 429). Removed `os.environ.get("LLM_API_KEY")` silent fallback and raw `e.response.text` error logging.
  - **Doctus & Credential Store Hardening (`F-04`, `F-07`, `F-08`, `F-09`):** Enforced HTTPS and global `follow_redirects=False` on `DoctusAdapter`, cleared cookies on exit, removed `response.url` logs and raw portal `Message`/`BlockedUntil`/`Location`/`Data` text from exceptions. Switched `FernetCredentialStore.save_credential()` to atomic `pg_insert(...).on_conflict_do_update(...)` and raised typed `CredentialDecryptionError` on `InvalidToken`. Removed `roll_number` from onboarding INFO log.
  - **LLM Summary & Error Boundary (`F-04`, `F-12`):** Replaced blocklist regex in `sanitize_result_summary()` with strict field allowlist; masked raw escaping exceptions in `ConversationService._execute_tool()` and `sync_attendance` tool; filtered secret-like keys from `ToolResultRef.arguments`.
  - **Telegram Log/Token Scrub (`F-09`, `F-10`):** Minimal surgical edit removing raw `text`/`short_text`/`raw_provider_data` logging and scrubbing bot tokens from `aiohttp` errors/exceptions without refactoring unrelated Telegram modules.
  - **Exact Unrounded Attendance Math:** Added `exact_is_below_target()`, `exact_safe_bunks()`, and `exact_classes_needed()` using `Decimal`, fixing rounding-before-comparison and float truncation in `calculate_bunk_allowance` and `calculate_recovery`; added `auto_sync` parameter to `calculate_bunk_allowance`.
  - **Status:** `IMPLEMENTED`, `TESTED` (`496 passed, 15 deselected, 9 warnings`). Not yet runtime-verified against live deployment.

- Sequential Relative Multi-Day Attendance Simulations (`app/intelligence/services/scenario_resolver.py`, `app/intelligence/tools/attendance_tools.py`, `app/intelligence/services/context_builder.py`, `app/intelligence/services/simulation_service.py`, `backend/tests/test_attendance_simulations.py`):
  - Sequential Relative Scenario Resolution: Updated `ScenarioResolver.resolve_scenario` to accept `then_skip_n_days` and `then_attend_n_days`. Supports chained Attend-Then-Skip (*"attend next 2 days and skip the following day"*) and Skip-Then-Attend (*"skip tomorrow and attend the next 2 days"*).
  - Chronological Anchor & Exclusion: `_find_next_n_instructional_dates` accepts `exclude_dates: set[date]` and `start_from_date: date`, anchoring the second block starting strictly from the day after the last date of the first block (`curr = base_start + 1`) and skipping already allocated or explicit dates.
  - Defensive Auto-Sequencing: When an LLM model emits both `attend_next_n_days` and `skip_next_n_days` without `then_*`, the resolver automatically sequences the actions (Attend first starting tomorrow, then Skip starting after the attended block) rather than scanning both from tomorrow, eliminating 100% of false `ScenarioConflictError` collisions while faithfully honoring student intent.
  - Genuine Conflict Preservation: Explicit contradictions on the exact same calendar date (e.g., `days_to_attend=['Friday']` and `days_to_skip=['Friday']`) continue to be strictly detected and rejected with `ScenarioConflictError`, maintaining backend security invariants.
  - Enhanced User Presentation: `ScheduleSimulationResult.scenario_dates` enriched to format dates with weekday names and explicit actions (e.g. `Thu, 22 Oct: ATTEND`, `Fri, 23 Oct: ATTEND`, `Sat, 24 Oct: SKIP`).
  - Fully Tested: Verified with 6 dedicated test cases in `TestSequentialRelativeScheduleSimulation` in `backend/tests/test_attendance_simulations.py` and 487 tests passing cleanly across the entire suite.

- Timetable Period Topology Alignment, Semantic Activity Filtering & Calculation Bypass Guards (`app/intelligence/services/scenario_resolver.py`, `app/intelligence/services/attendance_service.py`, `app/intelligence/services/conversation.py`, `app/intelligence/services/context_builder.py`, `app/intelligence/tools/attendance_tools.py`, `app/repositories/attendance.py`, `backend/tests/test_attendance_simulations.py`):
  - Canonical Timetable Period Slot Alignment: In `ScenarioResolver`, added `resolve_entry_period_spans(entry, period_grid)` aligning timetable entries to canonical `PERIOD_TIMES` slots ($P_1$ to $P_6$). Accurately expands 2-hour lab blocks (e.g. CM LAB 11:00–13:00 $\to$ $P_2, P_3$, CF LAB 14:40–16:40 $\to$ $P_5, P_6$) while preserving pre-split entries without double-counting, correctly reflecting 6 periods/hours instead of 4 on full lab days.
  - Semantic Activity Filtering: Added `is_attendance_eligible_entry(activity_type, activity_name)` across `ScenarioResolver` and `AttendanceService.calculate_classes_needed`. Excludes `SPORTS`, `LIBRARY`, `ECA`, and `MTP` only when their actual `ActivityType` semantics (`ActivityType.BREAK`, `ActivityType.ACTIVITY`) confirm they are non-attendance activities.
  - Intent-Policy Calculation Guard: In `ConversationService.process_message`, added `contains_ungrounded_attendance_calculation(raw_text)` to intercept unverified arithmetic claims (percentages, classes needed, hour projections) in LLM completions when no calculation/simulation tool was executed. Suppresses ungrounded mental math and provides grounded guidance without forcing the student to rephrase.
  - Direct Domain Rendering: Removed multi-day simulations (`simulate_schedule_scenario`, `simulate_subject_periods`) from `ATOMIC_QUERY_TOOLS` to route directly to `AttendanceRenderer`, cutting ~5,000 tokens per turn and eliminating Groq 429 cascades.
  - Eager Loading & MissingGreenlet Regression Defense: Added `.options(selectinload(AttendanceSnapshot.subjects))` to `AttendanceSnapshotRepository.get_latest_for_student` and `get_all_for_student`, completely eliminating `MissingGreenlet` errors on async session queries.
  - Fully Tested: Verified with 26 tests in `backend/tests/test_attendance_simulations.py` and 479 tests across the entire test suite.

- Token Payload Optimization, Bounded Retry Budget & Complete Weekly Schedule Intelligence (`app/intelligence/models/identity.py`, `app/intelligence/services/context_builder.py`, `app/intelligence/tools/registry.py`, `app/intelligence/tools/timetable_tools.py`, `app/intelligence/services/timetable_service.py`, `app/intelligence/rendering/schedule_renderer.py`, `app/intelligence/providers/openai_compatible.py`, `app/telegram/message_handler.py`, `backend/tests/test_timetable.py`, `backend/tests/test_conversational_mastery_deterministic.py`):
  - Exact Token Baseline Optimization: Measured exact serialized system prompt + tool schemas using JSON serialization and `cl100k_base` tokenization. Compressed baseline from 16,617 characters (~4,154 tokens) down to 15,391 characters (~3,847 tokens) even with the new 14th tool (`get_week_schedule`) included, securing ~4,153 tokens of headroom under Groq's 8,000 TPM limit.
  - Targeted Instruction Pruning: Stripped instructions for tools unavailable to the LLM (`simulate_day_absence`, `simulate_subject_periods`, `get_attendance_extremes`, `get_course_mapping`, `get_extracted_timetable`) and removed future product roadmaps from runtime LLM identity. Strictly preserved all core operating principles, `ACTION INTEGRITY INVARIANT`, authorization boundaries, confirmation protocols, context resolution, and deterministic attendance computation invariants.
  - Complete Weekly Timetable Intelligence: Added `get_week_schedule` across `TimetableService`, `timetable_tools`, and `CORE_TOOLS` (Tier 1 core tool count now 14). Reuses existing domain models, lab batch resolution (`resolve_batch_and_filter`), and day grouping. `ScheduleRenderer.render_week_schedule` handles confirmed, partial, empty-day, and missing/unconfirmed schedules with structured Telegram cards.
  - Bounded Retry Controller & Courteous Feedback: Replaced open-ended retries with a bounded retry budget (`max_single_wait=15.0s`, `max_total_retry_time=25.0s`) tracking cumulative retry wait across attempts. Raises typed `ProviderRateLimitError(retry_after=...)` on delay excess or budget exhaustion. Telegram message handler intercepts this error and informs the user courteously (`"Sir, our AI service is experiencing high traffic and is briefly rate-limited. Please wait about {wait_seconds} seconds before trying again."`) without stalling tasks or outputting raw stack traces.
  - Multi-Tenant Isolation & Correctness Tested: Verified with 54 unit and regression tests passing cleanly in `backend/tests/test_timetable.py` and `backend/tests/test_conversational_mastery_deterministic.py` (covering all days, empty days, ordering, batch resolution, unconfirmed/missing timetables, tenant isolation, retry limits, and natural-language intent routing).

- Conversational Natural Language Mastery, Async Safety, Context Defense & Dual-Track Evaluation Framework (`app/intelligence/services/attendance_service.py`, `app/intelligence/models/context.py`, `app/intelligence/services/conversation.py`, `app/intelligence/services/context_builder.py`, `app/intelligence/rendering/attendance_renderer.py`, `app/intelligence/providers/openai_compatible.py`, `backend/tests/test_conversational_mastery_deterministic.py`, `backend/tests/benchmark_live_llm_accuracy.py`):
  - Async Lazy-Loading Defense (Zero `.entries`): Completely removed un-awaited relationship `.entries` access on `confirmed_tt` in `AttendanceService.calculate_classes_needed`. Strictly queries `await timetable_service.entry_repo.get_for_timetable(confirmed_tt.id)`, eliminating `MissingGreenlet` / `greenlet_spawn` runtime crashes on async SQLAlchemy sessions.
  - Timetable Calculations & Lab Batch Filtering: Derives weekly instructional days and average classes per day from confirmed timetable entries using `resolve_batch_and_filter`, accurately filtering break periods and divided student lab batches (`Batch 1` vs `Batch 2`) to ensure calculations reflect the student's actual schedule.
  - Context Safety & Target Expiration: Added `last_target_percentage: float | None = None` to `ConversationContext`. Persisted only from validated, successful operations (`calculate_classes_needed`, `set_attendance_target`). Automatically clears (`new_target = None`) in `update_dialogue_state()` when switching away from attendance domain or into unrelated intents.
  - Approximate Timeline Labeling: In `AttendanceRenderer.render_recovery`, explicitly labels working-day estimates as approximate (`• Estimated Working Days: ~{days} {day_word} (approx.) (avg {avg} classes/day across {count} instructional days)`).
  - Production Provider Safeguard: Capped `Retry-After` in `OpenAICompatibleLLMProvider` to a maximum 30s threshold, preventing background worker or chat stalls when upstream providers return excessive rate limits.
  - Dual-Track Benchmark Architecture: Separated offline deterministic unit/regression tests (`backend/tests/test_conversational_mastery_deterministic.py`) from empirical live LLM evaluation (`backend/tests/benchmark_live_llm_accuracy.py`) evaluating 100 queries across 10 college student categories without equating mock passes to real-world language mastery.
  - Fully Tested: Verified with 480 unit, integration, and regression tests passing cleanly in `backend/tests`.

- Attendance Recovery Intelligence, Dynamic Working Days & Semantic Intent Disambiguation (`app/intelligence/services/attendance_service.py`, `app/intelligence/tools/attendance_tools.py`, `app/intelligence/tools/registry.py`, `app/intelligence/services/context_builder.py`, `app/intelligence/services/conversation.py`, `app/intelligence/rendering/attendance_renderer.py`, `app/intelligence/conversation/policy.py`):
  - `calculate_classes_needed` Added to Core Tools: Promoted recovery tool to `CORE_TOOLS` (now 13 core tools), giving the LLM direct semantic capability to answer "How many classes do I need to reach 75%?" without hallucinating arithmetic or misrouting to bunk allowance.
  - Timetable-Derived Working Day Calculation: `AttendanceService.calculate_classes_needed` queries confirmed timetable entries dynamically via `TimetableService` to count distinct instructional days per week and average scheduled sessions per day, deriving estimated calendar working days without hardcoding 5-day or 6-class assumptions.
  - Single Source of Truth for Recovery Math: `AttendanceService.calculate_bunk_allowance` reuses `calculate_recovery` directly when attendance is below target, populating `recovery_classes_needed` and preventing divergent arithmetic across tools.
  - Natural-Language Intent Hierarchy (Zero Keyword Rules): System prompt guides the LLM semantically to distinguish pure conversational banter/acknowledgements (strictly NO TOOL) from recovery queries (`calculate_classes_needed`) and absence allowance queries (`calculate_bunk_allowance`), eliminating sticky tool history bias without Python keyword or regex filters.
  - High-Density Recovery Presentation Cards: `AttendanceRenderer.render_recovery` renders structured, formatted cards with current attended/conducted/percentage, target percentage, classes needed, estimated working days, and feasibility notices.
  - Decoupled Presentation Layer Uniformity: All rendered tool cards routed through `ResponseStyleLayer.apply()` for clean spacing, whitespace normalization, and Telegram HTML safety.
  - Fully Tested: Verified with 18 tests in `backend/tests/test_attendance_intelligence_suite.py`, 7 tests in `backend/tests/test_conversational_synthesis.py`, and 56 tests in `backend/tests/test_intelligence.py`.
- Two-Tier Tool Architecture, LLM Schema Pruning & Pipeline Defense (`app/intelligence/tools/registry.py`, `app/intelligence/tools/__init__.py`, `app/intelligence/services/conversation.py`, `backend/tests/test_intelligence.py`):
  - Policy-Level Two-Tier Tool Architecture: `CORE_TOOLS: frozenset[str]` defined at the tool policy / registry layer exposes exactly 13 core semantic tools to LLM intent interpretation (`get_today_schedule`, `get_tomorrow_schedule`, `get_schedule_for_weekday`, `find_activity_details`, `confirm_timetable`, `get_overall_attendance`, `get_attendance_summary`, `calculate_bunk_allowance`, `calculate_classes_needed`, `simulate_schedule_scenario`, `set_attendance_target`, `sync_attendance`, `start_portal_connection`). 24 extended tools remain available in `ToolRegistry` for backend/internal dispatch without bloating prompt schemas.
  - 62.1% Schema Bloat Reduction: Cut tool schema character count from 17,805 chars (~4,451 tokens) down to 6,751 chars (~1,687 tokens), reducing total baseline request payload to ~4,057 tokens (well below the 5,000 token ceiling and preserving ~3,943 tokens of headroom under Groq's 8k TPM limit).
  - OpenAI Schema Isolation (`tool_def_to_openai`): Minimal OpenAI function schema converter strips `student_id` and adds nullable types for Groq compatibility while leaving internal security metadata (`requires_authorization`, `requires_confirmation`, `result_schema`, `arguments_schema`) intact on `ToolDefinition`.
  - Strict 5-Stage Execution Defense Pipeline (`_execute_tool`): Validates Tool Name -> Registered & Enabled in Registry -> Student Authorization Check -> Confirmation Check -> Argument Schema Validation (`validate_tool_arguments`) before executing. LLM cannot invoke unexposed tools or pass malformed types.
  - Zero-Leak Token Diagnostics Instrumentation: Structured logging of request token approximations (system, history, tools, user query) and provider-reported `prompt_tokens` without logging sensitive credentials, passwords, tokens, or cookies.
  - Fully Tested: Verified with 9 dedicated unit tests in `TestToolSchemaPruningAndExecutionSafety` and all 472 repository tests passing.
- Comprehensive Multi-Day, Mixed, Partial-Day, and Subject Attendance Simulations (`app/intelligence/services/scenario_resolver.py`, `app/intelligence/services/simulation_service.py`, `app/intelligence/tools/attendance_tools.py`, `app/intelligence/rendering/attendance_renderer.py`, `app/intelligence/services/conversation.py`):
  - Canonical Partial-Day Representation & Pure Session-Action Topology: Single canonical parameter `partial_day_scenarios: tuple[PartialDayRequest, ...]` converts natural-language partial-day intents into verified `ResolvedSessionAction` records. The deterministic simulation engine operates strictly on pure session actions without weekday string parsing.
  - Strict Session Validation & Conflict Prevention: Validates partial-day period requests against actual scheduled classes on that date (`InvalidSessionCountError`, e.g. "Sunday has only 2 scheduled classes, so I cannot skip the first 3 as requested"). Enforces strict session conflict defense (`SessionConflictError`), preventing any single session from being requested as both ATTEND and SKIP.
  - Elimination of MissingGreenlet via Explicit Repository Injection: Injected `TimetableEntryRepository` explicitly through the wiring layer and avoided relationship property inspection (`.entries`) on transient or detached SQLAlchemy instances, completely eliminating `MissingGreenlet` errors during async simulation execution.
  - Authoritative Stored Monthly Breakdown View: `get_attendance_summary` supports `view="monthly"` extracting stored portal fields (`monthly_attended`, `monthly_conducted`, `monthly_period`) from `SubjectAttendance` and rendering dedicated monthly breakdowns without recalculation from cumulative counts.
  - Decoupled Scenario Resolution (`ScenarioResolver`): Translates natural language days ("Monday", "tomorrow"), ISO dates, and relative instructional day counts ("next 3 days") into canonical, conflict-checked `ResolvedSessionAction` pairs.
  - Strict Conflict Detection: Rejects conflicting actions on the same calendar date (`ScenarioConflictError`). Validates mixed actions across distinct dates (e.g. attend Tuesday + skip Monday) without restriction.
  - Zero Sunday / Non-Working Assumptions: Instructional days are driven strictly by confirmed timetable sessions. Days with confirmed sessions are recognized as instructional days; sessionless days are skipped.
  - Lab Batch Ambiguity Defense: Proactively halts and raises `LabBatchAmbiguityError` if a student with an `UNKNOWN` lab batch attempts to simulate a date containing divided lab batches (`Batch 1` vs `Batch 2`).
  - Read-Only Deterministic Simulation Service (`AttendanceSimulationService`): Structurally isolated from `PortalSyncService` with zero Doctus network calls, ensuring simulations cannot trigger portal account lockouts. Reuses authoritative baseline reconciliation (`reconcile_snapshot_overall`) to correct legacy 6/6 corrupted snapshots to true cumulative sums (178/306) on read.
  - Subject-Level Period Simulation (`simulate_subject_periods`): Simulates missing or attending an arbitrary number of periods in a specific course by exact code or natural language query (e.g., "OS", "Operating Systems", "DAA"), recalculating subject attendance and ripple effects on overall attendance.
  - Fully Tested: Verified with 20 dedicated unit and integration tests in `backend/tests/test_attendance_simulations.py` and 463 repository-wide tests passing.
- Complete Attendance Intelligence Suite & Action Integrity Invariant (`app/intelligence/services/attendance_service.py`, `app/intelligence/tools/attendance_tools.py`, `app/intelligence/rendering/attendance_renderer.py`, `app/intelligence/services/conversation.py`):
  - Action Integrity Invariant: Beru may only claim a state-changing action was completed when an authorized backend mutation tool executes successfully and returns a verified committed result. Text generation alone is never evidence of state mutation. Unsupported or un-executed mutation intents trigger graceful capability refusal (`GRACEFUL_CAPABILITY_REFUSAL`) instead of hallucinating success.
  - Attendance Target Mutation (`set_attendance_target`): Validates target percentage between 1.0% and 100.0%, enforces authorization, checks idempotency, commits to PostgreSQL, verifies committed state via fresh DB re-read, records `AuditEventType.STUDENT_UPDATED` in `audit_events`, and returns verified post-mutation progress and metrics.
  - Safe Bunk Calculation (`calculate_bunk_allowance`): Deterministic calculation of maximum classes that can be safely missed without dropping below target: $B_{\max} = \max(0, \lfloor \frac{A - t \cdot C}{t} \rfloor)$. Supports zero-conducted guards ($C=0 \implies 0$), below-target detection ($A/C < t \implies 0$), single-subject querying, and overall summary with per-subject breakdown.
  - Full-Day Absence Simulation (`simulate_day_absence`): Date-aware leave simulation enforcing confirmed timetable presence (`TIMETABLE_REVIEW_PENDING` / `NO_TIMETABLE` errors if unconfirmed/missing), filtering by student lab batch, aggregating multiple periods of the same course on a given day, and computing a 3-tier safety status (`overall_safe`, `subjects_safe`, `is_safe`).
  - Attendance Extremes Querying (`get_attendance_extremes`): Identifies highest and lowest attendance subjects with graceful multi-subject tie grouping, showing percentage, classes conducted/attended, and distance from target.
  - Recovery Calculations & 100% Boundary Handling (`calculate_recovery`, `calculate_classes_needed`): Computes classes needed to reach target percentage overall or per-subject; handles $T=100.0\%$ target boundary correctly (returns `achievable=False` with descriptive explanation if any class was ever missed; returns `0` classes if attendance is already 100.0%); eliminates floating-point precision ceil artifacts via rounded division.
  - Taxonomy & Structured Renderers: Formally separates tools into `MUTATION_TOOLS`, `SIMULATION_TOOLS`, and `READ_TOOLS` (`ATOMIC_QUERY_TOOLS`), with specialized deterministic renderers in `AttendanceRenderer` (`render_set_target`, `render_bunk_allowance`, `render_day_absence`, `render_extremes`) wired into `ResponseRendererRegistry`.
- FastAPI application with lifespan management
- PostgreSQL database with SQLAlchemy 2.x async ORM
- Alembic migrations (11 migrations, chain verified)
- Student model with profile fields (name, attendance_target, briefing_time, timezone, lab_batch, graduation_year)
- Live Doctus Portal Integration & 4-Hour Freshness Sync (`app/integrations/portal/` & `app/core/concurrency.py`):
  - **Private Portal Adapter Boundary (Public Repo):** The institution-specific college portal login adapter (`doctus.py`) and HTML parser (`parser.py`) are replaced with interface-preserving stubs in this public repository. Live authentication, session handling, and attendance parsing live in the private deployment repository.
  - Lenient Parser Resilience (private repo): Institution-specific HTML parsing is omitted from this public repository.
  - Zero-Retry & Account Lockout Safeguards: Single-attempt login policy without background retry loops, immediate safe extraction of portal error messages (`Status == 0`, `BlockedUntil`, CAPTCHA), and safe non-sensitive exception handling preventing credential leakage.
  - Zero-Leak Credential Boundary: Interactive Telegram flow (`/connect_portal` or natural language 'connect my portal') steps student through `AWAITING_ROLL_NUMBER` → `AWAITING_PASSWORD`. Transport filter marks chat sensitive in `TelegramBotAdapter`, redacting `raw_provider_data` and log records, and calls Telegram Bot API `delete_message` immediately upon receiving password.
  - Auth-First Verification: Credentials verified against live Doctus before being encrypted with Fernet and saved to PostgreSQL. Failed authentication leaves existing working credentials untainted.
  - Lifecycle Tracking: Portal credentials track status (`CONNECTED`, `RECONNECT_REQUIRED`), `last_successful_auth_at`, `last_auth_failure_at`, and `last_sync_at`.
  - 4-Hour Freshness Engine: Attendance snapshots are considered fresh for 4 hours. Stale queries automatically trigger background Doctus sync.
  - Concurrency Locking: In-memory `KeyedLockManager` serializes concurrent portal requests per student, preventing duplicate Doctus requests and thundering herds.
  - Transient Portal Server Error Defense & Credential Isolation: Distinguishes between authentic credential rejections (`is_credential_rejection=True`, e.g. status != 1, invalid password, account locked) and transient portal infrastructure failures (HTTP 503 Service Unavailable during IIS app pool recycling, 502/504 Bad Gateway, pre-flight drops, timeouts). Transient portal errors preserve `CONNECTED` credential status in PostgreSQL and fall back gracefully to cached snapshots with informative provenance notices without falsely locking students into `RECONNECT_REQUIRED`.
  - Resilient Fallback & Zero Fabrication: If Doctus is unreachable (503, network drop, timeout), system falls back gracefully to the latest verified snapshot with `PORTAL_SNAPSHOT_STALE` provenance and a warning notice. If no cached snapshot exists, returns empty/unavailable without fabricating any attendance.
  - Attendance Provenance Presentation: `AttendanceRenderer` renders clean cards with provenance metadata badges (`📅 Synced live from Doctus just now`, `📅 Sourced from Doctus snapshot (time)`, `⚠️ Cached snapshot (Live refresh unavailable)`).
- Telegram Bot API adapter (long polling, message normalization, pure transport bridge, drop pending updates, HTML formatting with plain-text fallback retry on 400 error, sensitive chat redaction, message deletion)
- Telegram identity linking (challenge/verify flow with audit, HTML formatted token)
- Telegram message handler (idempotency, request-scoped DB sessions, identity resolution, request-scoped domain services, conversation pipeline, HTML parse mode default, credential onboarding flow interception)
- LLM provider abstraction (OpenAI-compatible + Mock; aliases for OpenRouter, Groq, OpenAI, NVIDIA, Ollama)
- Real LLM provider integration (wired in lifespan, dict/object message support, safe tool argument parsing, adaptive HTTP 429 backoff with Retry-After header parsing and non-crashing logger)
- Dual Attendance Reporting (Overall Cumulative & Monthly):
  - Portal HTML Parser (`DoctusParser._parse_overall_and_monthly`, private repo): Independently extracts monthly and cumulative metrics from total rows, disambiguating Fraction-First and Percentage-First forms without overwriting portal-calculated aggregates.
  - Domain Model & Renderer: `OverallAttendanceResult` and `PortalAttendance` DTO carry `monthly_attended`, `monthly_conducted`, `monthly_percentage`, and `monthly_period`. `AttendanceRenderer` renders both Overall Attendance (cumulative) and Current Month Attendance with badge indicators.
- Async Greenlet Safety in Portal Sync (`PortalSyncService.sync_attendance`):
  - Pre-commit extraction of `snapshot_id`, `captured_at`, `overall_percentage`, and in-memory DTO `len(attendance.subjects)` before `await self.session.commit()`. Eliminates `MissingGreenlet` exceptions triggered by async lazy-loading of expired relationship attributes post-commit.
- Read-Time Legacy Snapshot Reconciliation (`AttendanceService._reconcile_snapshot_overall`):
  - Non-mutating read-time compatibility fallback: For legacy snapshots stored prior to parser fix where overall aggregates were truncated (e.g. `6/6` instead of `178/306`), validates `0 <= sum_att <= sum_cond`, `sum_cond > 0`, and `snapshot.overall_conducted < sum_cond`. Reconciles authoritative totals from verified subject rows at read time, logs a diagnostic warning, and sets `legacy_snapshot_reconciled=True`. When `overall_conducted >= sum_cond`, portal aggregates remain strictly authoritative.
- Deterministic Target Metrics & Plain Natural Language Reporting (`AttendanceService` & `AttendanceRenderer`):
  - Single backend source of truth for target arithmetic: calculates `target_percentage`, `target_difference` (`percentage - target`), `target_status` (`below`, `at_target`, `above`), and `target_gap_percentage` (`abs(target_difference)`).
  - Clean natural language formatting: Completely removed confusing jargon ("margin", "deficit", "cushion"). Formatted as `• Status: ⚠️ {gap:.1f}% more needed to reach {target:.0f}%` (when below), `• Status: ✅ At {target:.0f}% target` (when at target), and `• Status: ✅ {diff:.1f}% above {target:.0f}% target` (when above).
  - LLM guidance in `ContextBuilder` and `ConversationalResponsePolicy`: Instructs LLM to rely strictly on verified tool results for target progress without performing LLM-side arithmetic or hardcoded persona matching.
- Dynamic Course Mapping & Friendly Name Resolution (`app/intelligence/tools/timetable_tools.py` & `TimetableService`):
  - `get_course_mapping`: Reads confirmed timetable entries to correlate course codes (e.g. `25PC1CS201`) with friendly names (`OOPJ`) dynamically. Flags conflicting names with `status="conflict"` and alternatives rather than guessing.
  - Atomic Query Synthesis: Added `get_course_mapping` to `ATOMIC_QUERY_TOOLS` for natural-language synthesis answering "What does 25PC1CS201 stand for?". Removed `get_subject_codes` from tool definitions to prevent raw code dumps.
- Natural Multi-Turn Dialogue State Tracking (`app/intelligence/models/context.py` & `ConversationService`):
  - Bounded Dialogue Metadata: Tracks `last_domain`, `last_intent`, `last_tool`, `last_entity`, and `last_semester` on `ConversationContext`.
  - Contextual System Prompt Injection: Injects recent turn metadata into LLM system prompt so follow-up queries (e.g. "Per subject?") resolve omitted subjects and parameters via natural language reasoning without keyword matching.
- Defense-in-Depth Raw Output Prevention & Sanitization:
  - `sanitize_result_summary`: Strips HTML tags and redacts sensitive keys/values (passwords, tokens, cookies, raw HTML) before storing in conversation history.
  - Conversation Interceptor: Catch-all check in `ConversationService` catches any raw dictionary or list strings starting and ending with `{}`/`[]` and forces fallback through deterministic renderers.
- Tool registry (automatic registration of all 22 timetable and 8 attendance tools)
- Conversational Synthesis & Persona Architecture (`app/intelligence/conversation/` & `app/intelligence/models/`):
  - Self-Model Persona Ownership: Permanently moved `"Sir"` into Beru's self-model (`honorific: str = "Sir"` in `BeruIdentity`), with dedicated `respectful_persona` behavioral principle.
  - `ConversationalResponsePolicy`: Codified 7 conversational rules (answer actual question first, use only relevant verified details, avoid database card dumps, address student naturally as Sir, maintain multi-turn continuity, preserve ambiguity, eliminate premature promises).
  - Hybrid Execution Routing in `ConversationService`: Atomic queries (`find_activity_details`, `find_faculty_details`, `find_room_details`) synthesize direct natural-language answers over verified backend data; structured collections (schedules, attendance math, analytics, briefings) retain 100% deterministic renderers.
  - Resilient Fallback: Any failure during LLM synthesis seamlessly falls back to the deterministic domain renderer.
  - Pure Sanitization & Telegram Formatting Layer (`ResponseStyleLayer`): Strictly handles Telegram HTML safety, unescaped `<`/`>` escaping, greeting cleanup, and whitespace normalization without mechanical "Sir" injection or sentence alteration.
- Decoupled Presentation Layer (`app/intelligence/rendering/`):
  - `ResponseRendererRegistry`: Dispatches tool execution results cleanly to domain renderers, supporting both result types and tool names.
  - `ScheduleRenderer`: Pure data formatting without hardcoded personality; structural period merging based on entry topology (`11:00 – 13:00 CM LAB`, `14:40 – 16:40 CF LAB`), dynamic batch resolution against student profile, faithful ambiguity preservation when batch is unknown, deterministic missing-field omission (omits room and faculty when not specified). Renderers for activity details, faculty details, room details, and schedule analytics.
  - `AttendanceRenderer`: Pure data formatting for attendance metrics with bold labels, code badges, status indicators (✅, ⚠️), and deficit projections.
  - `BriefingRenderer`: Pure data formatting for morning briefing cards with schedule highlights and key metrics.
  - `StyleContract`: Global standard enforcing bold labels, minimal emojis, and stripping repetitive greetings ('Hey Harsh!').
- Encyclopedic Timetable Query Tools & Backend Logic (`app/intelligence/tools/timetable_tools.py`):
  - `find_activity_details`: Looks up courses/labs across the timetable or specific days; merges contiguous lab blocks; resolves student lab batch (`Batch 1`/`Batch 2`); reports room and faculty faithfully with automatic fallback to timetable `default_classroom` when specific room is not set.
  - `find_faculty_details`: Supports faculty directory mode, course/subject instructor lookup, and professor teaching schedules without unrelated room leakage.
  - `find_room_details`: Looks up classroom and lab schedules; checks against student's `default_classroom`.
  - `query_schedule_analytics`: Calculates deterministic timetable metrics:
    - `subject_count`: Course frequency per week and remaining sessions from current weekday forward.
    - `classes_vs_labs`: Lecture counts/hours vs practical lab counts/hours and total workload.
    - `daily_workload`: Hours and session count distribution per day (Mon–Sat) with busiest and lightest days.
    - `free_slots`: Calculates break periods and free intervals between scheduled classes.
  - Clarified semantic tool capabilities: `get_timetable_status` for document lifecycle state, `query_schedule_analytics` for quantitative calculations and counting.
- Database Room & Faculty Enrichment:
  - Confirmed timetable entries enriched with verified room, faculty, and course codes from the timetable PDF legend (`5_6185777998969446650.pdf`).
- Timetable service (state machine, extraction, confirmation, queries; no auto-confirm — explicit student confirmation required)
- Hybrid timetable extractor (PDF vector table extraction + RapidOCR fallback for scanned/image PDFs and photos)
- Timetable review surface (weekday grid formatter, photo upload through hybrid extractor, pending timetable with entries fetch)
- Timetable correction tools (get_extracted_timetable, update/add/delete entry — REVIEW_REQUIRED only)
- Briefing time setup tool (set_briefing_time)
- Week/weekday/metadata query tools (get_week_schedule with week/days dictionary key resolution, get_schedule_for_weekday with resilient weekday argument normalization, get_timetable_metadata)
- Course metadata mapped onto entries during extraction (course_code, faculty)
- Attendance service (deterministic calculations, simulations, recovery)
- Briefing service (deterministic facts + natural language rendering)
- Briefing scheduler (per-student timezone/time, idempotent delivery)
- Briefing delivery tracking (PostgreSQL, unique constraint on student_id + delivery_date)
- Portal adapter (Doctus login, semester retrieval, attendance parsing)
- Portal credential store (encrypted)
- Portal sync service
- Security: authentication context, authorization, audit logging
- Multi-user isolation (Student ownership root)
- Rate limiting (per student, in-memory)

## TESTED

- 477 tests pass (9 warnings related to unawaited test mocks in telegram message handler)
- Test coverage: attendance, auth, briefing, briefing delivery, briefing scheduler, health, intelligence (real LLM provider, aliases, tool execution, multi-turn dialogue state, raw output prevention), models, portal, student profile, telegram isolation, telegram message handler (media download, photo through extractor, multi-turn context), telegram startup, timetable, whatsapp isolation, timetable end-to-end onboarding suite (`test_timetable_onboarding_e2e.py`: 19 tests), golden output test suite (`test_golden_outputs.py`: 14 tests), semantic-invariance and analytics suite (`test_semantic_invariance.py`: 13 tests), conversational synthesis suite (`test_conversational_synthesis.py`: 6 tests), conversational multi-turn suite (`test_conversational_multi_turn.py`: 3 tests), raw output prevention suite (`test_raw_output_prevention.py`: 3 tests), and the live portal integration & freshness test suites (17 tests in `test_portal_sync_and_freshness.py` verifying keyed locks, 4-hr TTL, redirect notices, post-commit greenlet safety, plain target status rendering, and non-mutating read-time legacy snapshot reconciliation, plus 48 tests in `test_portal.py` and portal security/onboarding suites)
- Flaky bug fixed: `test_get_next_class` clock flakiness resolved with deterministic `from_time`
- Ruff: clean on all source files
- Mypy: clean on all source files

## RUNTIME VERIFIED

- Telegram bot initializes and connects (getMe succeeds)
- Telegram long polling is active (getUpdates loop running)
- Telegram /start flow creates challenge and sends onboarding message
- Telegram message handler processes messages through conversation pipeline with request-scoped database sessions
- Standard output logging configured via basicConfig with log_level from settings
- Real Groq LLM provider operational with tool calls (student_id stripped from LLM-facing schemas)
- Graceful error fallback: Telegram conversation errors send user-friendly message instead of silent drop
- Briefing scheduler queries active students and checks briefing time
- Database queries execute successfully (PostgreSQL)
- TelegramLinkingChallengeRepository session factory pattern works correctly
- Enum casting for PostgreSQL enum types works correctly
- Multi-turn conversation context maintains chat turns in memory
- Timetable awareness injected into LLM prompt
- TelegramBotAdapter download_file retrieves binary documents from Telegram Bot API

## USER VERIFIED

- User confirmed live conversational response on Telegram ("the response was good for testing, i spoke to it...").
- **Timetable Onboarding & Natural Language Querying Live on Telegram (Phase 4):**
  - Live PDF timetable upload and hybrid extraction of 28 schedule entries with classroom, branch, semester metadata.
  - Formatted weekday review grid presentation via Telegram.
  - Conversational lab batch resolution ("Batch 1" cleanly disambiguating slash labs, e.g., CF LAB selected over CN LAB).
  - Explicit timetable confirmation and version activation.
  - Natural-language schedule queries ("What classes do I have on Tuesday?") executing deterministic backend tool dispatch and delivering accurate Tuesday classes with timing and course names directly to the student on Telegram, confirmed by the user ("working absolutely fine!!").

## PARTIALLY IMPLEMENTED

- **Portal sync automation:** Portal adapter and sync service exist, but automatic sync before attendance queries is not wired into the conversation flow.
- **Error recovery in scheduler:** Failed briefing deliveries are recorded but not automatically retried.
- **Telegram message idempotency:** In-memory `_processed_updates` set is not persistent across restarts.

## KNOWN BUGS

None.

## KNOWN LIMITATIONS

- **In-memory conversation context:** Conversation context persists in-memory per student; restart resets conversation history.
- **In-memory idempotency:** Telegram update deduplication is in-memory only; restart loses state.
- **No automatic portal sync:** Attendance data must be manually synced; conversation flow doesn't trigger sync.
- **Single active Telegram identity:** Student can only have one active Telegram identity at a time.
- **No retry mechanism for failed briefings:** Failed deliveries are logged but not retried.
- **No webhook support:** Telegram uses long polling only; no webhook infrastructure.
- **Briefing scheduler is in-process:** Runs as asyncio task; not a separate worker process.

## CURRENT BLOCKERS

None.

## CURRENT INTEGRATION STATE

| Integration | Status | Notes |
|-------------|--------|-------|
| Telegram | ✅ Live & User Verified | Bot polling, /start linking, message handling, media ingestion, schedule queries |
| LLM | ✅ Wired & Verified | Groq real provider active, natural multi-turn conversation, anti-hallucination guard |
| Authentication/Linking | ✅ Working | Challenge/verify flow, audit logging |
| Conversation Context | ✅ Working | Multi-turn history persistent per student session |
| Timetable | ✅ Live & User Verified | State machine, PDF/photo extraction, review grid, confirmation tool, batch resolution, queries |
| Attendance | ✅ Working | Deterministic calculations, simulations |
| Doctus Portal | ✅ Implemented | Login, parsing, sync; not runtime-verified |
| Briefing/Scheduler | ✅ Working | Per-student timezone, idempotent delivery |
| Database | ✅ Working | PostgreSQL, 10 migrations, all models |
| Workers | ✅ Working | Briefing scheduler as asyncio task |

## RECENT IMPORTANT CHANGES

| Commit | Description |
|--------|-------------|
| `97241dc` | feat(intelligence): support sequential relative multi-day attendance simulations |
| `16e4b8a` | feat(intelligence): implement FallbackLLMProvider with gpt-oss primary and qwen fallback |
| `baa2f7d` | feat(intelligence): align timetable period topology, semantic activity filtering, and calculation bypass guards |
| `d3812ac` | feat(intelligence): token baseline compression, bounded retry controller & weekly schedule intelligence |
| `bcef142` | feat(intelligence): conversational mastery, async relationship defense, target context safety & dual-track benchmark |
| `0589854` | feat(intelligence): recovery intelligence, dynamic timetable days & semantic intent disambiguation |
| `fe0efc9` | feat(portal): defend against transient portal errors (503/timeouts) and isolate credential invalidation |
| `12e54d7` | docs: update branch reference to main and commit index |
| `2568bfb` | feat(intelligence): two-tier tool architecture, 62% schema bloat pruning & execution pipeline defense |
| `d8807cf` | feat(intelligence): canonical partial-day attendance simulation, pure session topology, MissingGreenlet fix |
| `d26f4d3` | feat(attendance): multi-day, mixed, and subject attendance simulations with zero portal risk |
| `c290bc1` | feat(attendance): complete attendance intelligence suite & Action Integrity Invariant |
| `b196cea` | fix(portal): fix portal sync greenlet error, read-time snapshot reconciliation, target status clarity |
| `e33cac9` | Allow null for optional tool arguments preventing Groq 400 validation error |
| `e043673` | Dual overall/monthly attendance, multi-turn dialogue state & course mapping |

## CURRENT NEXT ACTION

1. **Two-Tier Tool Architecture & Schema Pruning**: Completed, verified with 472 passing tests, and pushed to `main` branch at `https://github.com/Harshik-13/Beru`.
2. **Qwen 3.8 27B Benchmark**: Phase 1 verified with 100% tool routing accuracy (36/36) and 100% execution pipeline safety at ~0.58s latency.
3. **LLM Provider Configuration**: Configured and live with `FallbackLLMProvider`:
   - Primary: `openai/gpt-oss-120b` (Groq)
   - Fallback: `qwen/qwen3.8-27b` (Groq, automatic failover on 429/TPD wall or timeout).
4. **Next Focus**:
   - Live end-to-end testing with Harshik on Telegram.
   - Complete Phase 2 benchmark evaluation.