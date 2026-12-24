# PROJECT.md — Beru

## Project Identity

- **Name:** Beru
- **Release:** V1 — Attendance (Private Alpha)
- **Platform:** Responsive Web Application (mobile-first, desktop left-rail layout)
- **Initial Integration:** VNR VJIET / Doctus (read-only)
- **Purpose:** Help college students immediately answer:
  1. Where do I currently stand with my attendance?
  2. Which subjects require my attention?
  3. How many classes can I miss or must I attend to maintain my target?

## V1 Scope (In Scope)

- Passwordless **Google OpenID Connect** sign-in (single explicitly allowlisted institutional Workspace account)
- Dedicated HTTPS **Doctus portal connection** (connect, manual sync, disconnect, failed auth preserves last valid credential)
- **Overall & subject-wise attendance dashboard** (Option B: Gemini-inspired inline prompt bar + vertically scrollable subject cards)
- **Exact deterministic attendance calculator** (`bunk`, `recovery`, `what_if`) with zero LLM or timetable dependency
- **Minimal read-only AI attendance assistant** (6 in-memory tools, minimized backend context, graceful `503` isolation)
- **Account & portal settings** (masked Google email, portal status, isolated credential form, attendance target, logout)
- **Single-container packaging** (`Dockerfile` serving `frontend/dist` from FastAPI, single Uvicorn worker, PostgreSQL)

## Explicitly Out of V1 Scope (Deferred / Dormant)

- Telegram bot (`TELEGRAM_ENABLED=false` — legacy modules kept dormant)
- WhatsApp integration (legacy `baileys_sessions/` tracked files removed; `backend/app/whatsapp/` kept dormant)
- Daily briefings, timetable ingestion/management, announcements, email, assignments, exam prep
- Multi-student public registration & multi-college portal support
- Attendance modifications or any college portal write operations

## Non-Negotiable Constraints

1. **Backend is the security boundary.** LLM is never a security or math authority.
2. **Portal credentials never enter Telegram, browser storage, logs, or LLM context.**
3. **Google identity and Doctus portal identity are separate authentication boundaries.**
4. **Doctus currently exposes `protected_student_id` rather than a canonical roll number** — keep V1 restricted to the single independently verified pilot account (`students.verified_roll_hash`).
5. **Failed portal sync preserves the last successful attendance snapshot.**
