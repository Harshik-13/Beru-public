"""V1 Web Authentication routes backed by Google OIDC (single-pilot allowlist).

Guardrail 1: `GET /api/v1/auth/me` recomputes CSRF token deterministically via
`derive_csrf_token(session_id, token_hash, secret_key)` — never reversing stored hash.

Guardrail 2: Callback `code` and `state` query params are NEVER logged anywhere.
All logging uses `log_event()` with strictly allowlisted keys only.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import NAMESPACE_DNS, uuid5

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.structured_logging import log_event
from app.security.persistent_rate_limit import (
    check_persistent_limit,
    hmac_ip_pseudonym,
)
from app.models.app_user import AppUserStatus
from app.repositories.app_session import AppSessionRepository
from app.repositories.app_user import AppUserRepository
from app.repositories.student import StudentRepository
from app.security.audit import AuditService
from app.security.google_oidc import (
    OIDC_TX_TTL_SECONDS,
    GoogleOIDCClient,
    GoogleOIDCError,
)
from app.security.web_auth import (
    AuthenticatedWebSession,
    create_web_session,
    derive_csrf_token,
    get_db,
    get_oidc_cookie_name,
    get_session_cookie_name,
    is_cookie_secure,
    require_csrf,
    require_web_session,
)

logger = logging.getLogger("beru.auth")
router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

AUTH_RATE_LIMIT_MAX_REQUESTS = 15
AUTH_RATE_LIMIT_WINDOW_SECONDS = 60


def get_google_oidc_client() -> GoogleOIDCClient:
    """Factory dependency so tests can override with mocked JWKS/HTTP client."""
    return GoogleOIDCClient(
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        redirect_uri=settings.google_redirect_uri,
        allowed_hd=settings.google_allowed_hd,
        secret_key=settings.secret_key,
    )


async def _check_ip_rate_limit(
    db: AsyncSession, request: Request, scope: str
) -> None:
    # Use verified peer host only — never trust arbitrary client X-Forwarded-For headers.
    client_host = request.client.host if request.client else "unknown"
    ip_hash = hmac_ip_pseudonym(client_host)
    await check_persistent_limit(
        db,
        bucket_key=f"auth_ip:{scope}:{ip_hash}",
        max_requests=AUTH_RATE_LIMIT_MAX_REQUESTS,
        window_seconds=AUTH_RATE_LIMIT_WINDOW_SECONDS,
    )


def _mask_email(email: str) -> str:
    if "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    if len(local) <= 2:
        return f"*@{domain}"
    return f"{local[0]}***{local[-1]}@{domain}"


def _login_error_redirect(error_code: str) -> RedirectResponse:
    resp = RedirectResponse(url=f"/login?error={error_code}", status_code=302)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.delete_cookie(
        key=get_oidc_cookie_name(),
        path="/",
        secure=is_cookie_secure(),
        httponly=True,
        samesite="lax",
    )
    return resp


@router.get("/google/login")
async def google_login(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    oidc_client: Annotated[GoogleOIDCClient, Depends(get_google_oidc_client)],
) -> RedirectResponse:
    """Start Google OIDC Authorization Code flow with state, nonce, and PKCE."""
    await _check_ip_rate_limit(db, request, "google_login")
    try:
        auth_url, sealed_cookie = oidc_client.build_authorization_request()
    except GoogleOIDCError as exc:
        log_event(
            logger,
            logging.WARNING,
            "google_oidc_start_failed",
            reason_code=exc.reason_code,
        )
        return _login_error_redirect("oidc_unavailable")

    resp = RedirectResponse(url=auth_url, status_code=302)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.set_cookie(
        key=get_oidc_cookie_name(),
        value=sealed_cookie,
        max_age=OIDC_TX_TTL_SECONDS,
        httponly=True,
        secure=is_cookie_secure(),
        samesite="lax",
        path="/",
    )
    log_event(logger, logging.INFO, "google_oidc_login_redirect")
    return resp


@router.get("/google/callback")
async def google_callback(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    oidc_client: Annotated[GoogleOIDCClient, Depends(get_google_oidc_client)],
    code: str = "",
    state: str = "",
    error: str = "",
) -> RedirectResponse:
    """Handle Google OIDC callback. NEVER logs `code`, `state`, or token claims."""
    await _check_ip_rate_limit(db, request, "google_callback")

    if error:
        log_event(
            logger,
            logging.WARNING,
            "google_oidc_callback_provider_error",
            reason_code="provider_error",
        )
        return _login_error_redirect("oidc_cancelled")

    sealed_tx = request.cookies.get(get_oidc_cookie_name(), "")
    try:
        identity = await oidc_client.exchange_and_verify(
            code=code,
            returned_state=state,
            sealed_tx_cookie=sealed_tx,
        )
    except GoogleOIDCError as exc:
        audit = AuditService(db)
        await audit.log_google_login_rejected(reason_code=exc.reason_code)
        await db.commit()
        log_event(
            logger,
            logging.WARNING,
            "google_oidc_callback_rejected",
            reason_code=exc.reason_code,
        )
        return _login_error_redirect(exc.reason_code)

    user_repo = AppUserRepository(db)
    audit = AuditService(db)

    # 1. Subsequent logins MUST resolve strictly by permanent Google `sub`
    user = await user_repo.get_by_google_sub(identity.sub)
    if user is not None:
        if user.status != AppUserStatus.ACTIVE.value:
            await audit.log_google_login_rejected(
                reason_code="account_disabled", student_id=user.student_id
            )
            await db.commit()
            log_event(
                logger,
                logging.WARNING,
                "google_login_disabled_user",
                student_id=str(user.student_id),
            )
            return _login_error_redirect("account_disabled")
        if user.google_hd.lower() != identity.hd.lower():
            await audit.log_google_login_rejected(
                reason_code="hd_mismatch", student_id=user.student_id
            )
            await db.commit()
            return _login_error_redirect("oidc_domain_rejected")
        await user_repo.touch_login(
            user.id,
            email_normalized=identity.email_normalized,
            display_name=identity.display_name,
        )
    else:
        # 2. First login ONLY: require explicit allowlist (single or comma-separated) AND unbound pending row
        allowed_emails = {
            item.strip().lower()
            for item in (settings.google_pilot_allowed_email or "").split(",")
            if item.strip()
        }
        if not allowed_emails or identity.email_normalized not in allowed_emails:
            await audit.log_google_login_rejected(reason_code="not_allowlisted")
            await db.commit()
            log_event(
                logger,
                logging.WARNING,
                "google_login_not_allowlisted",
                reason_code="not_allowlisted",
            )
            return _login_error_redirect("not_authorized")

        existing_by_email = await user_repo.get_by_email(identity.email_normalized)
        if existing_by_email is not None and existing_by_email.google_sub is not None:
            # Never overwrite an already-bound Google `sub` or auto-link by email!
            await audit.log_google_sub_binding_conflict(
                reason_code="email_already_bound_to_different_sub"
            )
            await db.commit()
            log_event(
                logger,
                logging.WARNING,
                "google_sub_binding_conflict",
                reason_code="already_bound",
            )
            return _login_error_redirect("account_conflict")

        user = await user_repo.atomic_bind_google_sub(
            email_normalized=identity.email_normalized,
            google_sub=identity.sub,
            google_hd=identity.hd,
            display_name=identity.display_name,
        )
        if user is None:
            await audit.log_google_login_rejected(reason_code="not_provisioned")
            await db.commit()
            return _login_error_redirect("not_authorized")

    raw_session_token, _csrf_token, expires_at = await create_web_session(
        db,
        user_id=user.id,
        student_id=user.student_id,
    )
    await audit.log_google_login_success(student_id=user.student_id)
    await db.commit()

    max_age = max(0, int((expires_at - datetime.now(UTC)).total_seconds()))
    resp = RedirectResponse(url="/dashboard", status_code=302)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.delete_cookie(
        key=get_oidc_cookie_name(),
        path="/",
        secure=is_cookie_secure(),
        httponly=True,
        samesite="lax",
    )
    resp.set_cookie(
        key=get_session_cookie_name(),
        value=raw_session_token,
        max_age=max_age,
        httponly=True,
        secure=is_cookie_secure(),
        samesite="lax",
        path="/",
    )
    log_event(
        logger,
        logging.INFO,
        "google_login_success",
        student_id=str(user.student_id),
    )
    return resp


@router.get("/me")
async def get_me(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_web_session)],
) -> dict[str, Any]:
    """Return active user profile and derived CSRF token (never reverses stored hash)."""
    response.headers["Cache-Control"] = "no-store"
    student_repo = StudentRepository(db)
    student = await student_repo.get_by_id(web_session.student_id)
    csrf_token = derive_csrf_token(
        web_session.session_id,
        web_session.token_hash,
        settings.secret_key,
    )
    return {
        "display_name": web_session.display_name or (student.name if student else "Student"),
        "email_masked": _mask_email(web_session.email_normalized),
        "attendance_target": (
            float(student.attendance_target)
            if student and student.attendance_target is not None
            else 75.0
        ),
        "csrf_token": csrf_token,
    }


@router.post("/logout")
async def logout(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_csrf)],
) -> dict[str, bool]:
    """Revoke server-side session and clear browser session cookie."""
    response.headers["Cache-Control"] = "no-store"
    session_repo = AppSessionRepository(db)
    await session_repo.revoke(web_session.session_id)
    audit = AuditService(db)
    await audit.log_web_logout(student_id=web_session.student_id)
    await db.commit()

    response.delete_cookie(
        key=get_session_cookie_name(),
        path="/",
        secure=is_cookie_secure(),
        httponly=True,
        samesite="lax",
    )
    log_event(
        logger,
        logging.INFO,
        "web_logout",
        student_id=str(web_session.student_id),
    )
    return {"ok": True}
