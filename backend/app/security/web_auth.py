"""Server-side opaque web session & CSRF management (no raw tokens stored in DB).

Guardrail 1 resolution (CSRF token issuance without recovering from stored hash):
- The raw CSRF token for an active session is deterministically derived from
  `(session_id, token_hash)` using an HKDF-derived server key (`beru-csrf-v1`).
- Only `SHA-256(csrf_token)` is stored in `app_sessions.csrf_token_hash`.
- `GET /api/v1/auth/me` recomputes the exact same `csrf_token` from the active
  session and server key — never reversing a stored hash!
- Every state-changing request must supply both exact `Origin` match and an
  `X-CSRF-Token` header whose SHA-256 matches `app_sessions.csrf_token_hash`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppEnvironment, settings
from app.core.database import async_session_factory
from app.models.app_user import AppUserStatus
from app.repositories.app_session import AppSessionRepository
from app.repositories.app_user import AppUserRepository

PROD_SESSION_COOKIE_NAME = "__Host-beru_session"
DEV_SESSION_COOKIE_NAME = "beru_session"
PROD_OIDC_COOKIE_NAME = "__Host-beru_oidc_tx"
DEV_OIDC_COOKIE_NAME = "beru_oidc_tx"


def get_session_cookie_name() -> str:
    if settings.app_env == AppEnvironment.PRODUCTION:
        return PROD_SESSION_COOKIE_NAME
    return DEV_SESSION_COOKIE_NAME


def get_oidc_cookie_name() -> str:
    if settings.app_env == AppEnvironment.PRODUCTION:
        return PROD_OIDC_COOKIE_NAME
    return DEV_OIDC_COOKIE_NAME


def is_cookie_secure() -> bool:
    return bool(
        settings.app_env == AppEnvironment.PRODUCTION
        or settings.app_public_origin.lower().startswith("https://")
    )


def hash_token(raw_token: str) -> str:
    """Compute lowercase SHA-256 hex digest of an opaque token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _derive_csrf_hmac_key(secret_key: str) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"beru-v1-key-derivation",
        info=b"beru-csrf-v1",
    )
    return hkdf.derive(secret_key.encode("utf-8"))


def derive_csrf_token(session_id: UUID, token_hash: str, secret_key: str) -> str:
    """Deterministically compute raw CSRF token bound to `(session_id, token_hash)`.

    Never reads or reverses `csrf_token_hash` from the database.
    """
    key = _derive_csrf_hmac_key(secret_key)
    msg = f"{session_id}:{token_hash}".encode("ascii")
    digest = hmac.new(key, msg, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@dataclass(frozen=True, slots=True)
class AuthenticatedWebSession:
    """Verified active web session bound to one Student and Google `sub`."""

    session_id: UUID
    user_id: UUID
    student_id: UUID
    token_hash: str
    csrf_token_hash: str
    display_name: str | None
    email_normalized: str


async def create_web_session(
    session: AsyncSession,
    *,
    user_id: UUID,
    student_id: UUID,
) -> tuple[str, str, datetime]:
    """Create a new server-side session; returns `(raw_session_token, csrf_token, expires_at)`."""
    session_id = uuid4()
    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_token(raw_token)
    csrf_token = derive_csrf_token(session_id, token_hash, settings.secret_key)
    csrf_token_hash = hash_token(csrf_token)
    expires_at = datetime.now(UTC) + timedelta(hours=settings.session_ttl_hours)

    repo = AppSessionRepository(session)
    await repo.create(
        session_id=session_id,
        user_id=user_id,
        student_id=student_id,
        token_hash=token_hash,
        csrf_token_hash=csrf_token_hash,
        expires_at=expires_at,
    )
    return raw_token, csrf_token, expires_at


async def get_db() -> AsyncSession:
    async with async_session_factory() as session:
        yield session


async def require_web_session(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AuthenticatedWebSession:
    """Validate opaque session cookie against PostgreSQL `app_sessions` & `app_users`."""
    raw_cookie = request.cookies.get(get_session_cookie_name())
    if not raw_cookie:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error_code": "UNAUTHENTICATED"},
        )

    token_hash = hash_token(raw_cookie)
    session_repo = AppSessionRepository(db)
    app_session = await session_repo.get_active_by_token_hash(token_hash)
    if app_session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error_code": "SESSION_INVALID"},
        )

    user_repo = AppUserRepository(db)
    user = await user_repo.get_by_id(app_session.user_id)
    if (
        user is None
        or user.status != AppUserStatus.ACTIVE.value
        or not user.google_sub
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error_code": "ACCOUNT_DISABLED"},
        )

    return AuthenticatedWebSession(
        session_id=app_session.id,
        user_id=user.id,
        student_id=user.student_id,
        token_hash=app_session.token_hash,
        csrf_token_hash=app_session.csrf_token_hash,
        display_name=user.display_name,
        email_normalized=user.email_normalized,
    )


def require_csrf(
    request: Request,
    web_session: Annotated[AuthenticatedWebSession, Depends(require_web_session)],
) -> AuthenticatedWebSession:
    """Enforce exact `Origin` match and constant-time `X-CSRF-Token` verification."""
    expected_origin = settings.app_public_origin.rstrip("/").lower()
    origin = (request.headers.get("origin") or "").rstrip("/").lower()
    if (
        not expected_origin
        or not origin
        or not origin.isascii()
        or not hmac.compare_digest(origin, expected_origin)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error_code": "INVALID_ORIGIN"},
        )

    csrf_header = request.headers.get("x-csrf-token") or ""
    if not csrf_header or not hmac.compare_digest(
        hash_token(csrf_header), web_session.csrf_token_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error_code": "INVALID_CSRF_TOKEN"},
        )

    return web_session
