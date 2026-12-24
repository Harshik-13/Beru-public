"""V1 Portal connection, status, manual sync, and disconnect endpoints.

Security guarantees:
- Authenticated web session required on every endpoint (server-derived `student_id`).
- CSRF + exact Origin validation required on every POST.
- Guardrail 3: `POST /connect` verifies `HMAC-SHA256(roll_number)` against the
  independently provisioned `students.verified_roll_hash` before contacting Doctus
  or persisting credentials.
- No database transaction is held open during external Doctus HTTP calls.
- Failed authentication never overwrites existing valid credentials.
- Credentials, raw portal errors, and `protected_student_id` are never logged or returned.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import NAMESPACE_DNS, uuid5

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import async_session_factory
from app.core.structured_logging import log_event
from app.integrations.portal.credential_store import (
    FernetCredentialConfig,
    FernetCredentialStore,
)
from app.integrations.portal.doctus import (
    DoctusAdapter,
    DoctusAdapterError,
    DoctusLoginError,
)
from app.integrations.portal.sync_lease import (
    PortalSyncLeaseLostError,
    acquire_sync_lease,
    get_sync_state,
    lease_renewal_heartbeat,
    release_sync_lease,
)
from app.integrations.portal.sync_service import (
    PortalCredentialsMissingError,
    PortalLoginError,
    PortalSyncConflictError,
    PortalSyncError,
    PortalSyncService,
)
from app.models.portal_credential import PortalCredentialStatus
from app.repositories.portal_credential import PortalCredentialRepository
from app.repositories.student import StudentRepository
from app.security.audit import AuditService
from app.security.persistent_rate_limit import (
    check_persistent_limit,
    student_bucket_key,
)
from app.security.web_auth import (
    AuthenticatedWebSession,
    get_db,
    require_csrf,
    require_web_session,
)

logger = logging.getLogger("beru.portal")
router = APIRouter(prefix="/api/v1/portal", tags=["portal"])

_ROLL_PATTERN = re.compile(r"^[A-Z0-9]{4,20}$")
PORTAL_AUTH_MAX_REQUESTS = 5
PORTAL_AUTH_WINDOW_SECONDS = 3600
PORTAL_SYNC_MAX_REQUESTS = 10
PORTAL_SYNC_WINDOW_SECONDS = 300


class PortalConnectRequest(BaseModel):
    roll_number: str = Field(min_length=4, max_length=20)
    password: str = Field(min_length=1, max_length=256)


def _hash_roll(roll_number: str) -> str:
    return hmac.new(
        settings.portal_identity_hmac_key.encode("utf-8"),
        f"doctus:{roll_number.strip().upper()}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _set_no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"


def _compute_portal_state(
    *,
    is_syncing: bool,
    last_err: str | None,
    credential: Any,
) -> tuple[str, bool, str | None, str | None, str | None]:
    if is_syncing:
        last_sync = credential.last_sync_at.isoformat() if credential and credential.last_sync_at else None
        trust = credential.binding_trust_level if credential else None
        return "SYNCING", False, last_sync, trust, None

    if credential is None:
        return "NOT_CONNECTED", False, None, None, None

    last_sync_dt = credential.last_sync_at
    last_sync_str = last_sync_dt.isoformat() if last_sync_dt else None
    is_stale = True
    if last_sync_dt is not None:
        if last_sync_dt.tzinfo is None:
            last_sync_dt = last_sync_dt.replace(tzinfo=UTC)
        is_stale = (datetime.now(UTC) - last_sync_dt) > timedelta(
            hours=settings.attendance_stale_after_hours
        )

    if credential.status == PortalCredentialStatus.RECONNECT_REQUIRED.value:
        return (
            "RECONNECT_REQUIRED",
            is_stale,
            last_sync_str,
            credential.binding_trust_level,
            last_err or "RECONNECT_REQUIRED",
        )
    if last_err:
        return (
            "SYNC_FAILED",
            is_stale,
            last_sync_str,
            credential.binding_trust_level,
            last_err,
        )
    return (
        "CONNECTED",
        is_stale,
        last_sync_str,
        credential.binding_trust_level,
        None,
    )


@router.get("/status")
async def get_portal_status(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_web_session)],
) -> dict[str, Any]:
    """Return normalized portal connection and sync status (zero secret fields)."""
    _set_no_store(response)
    cred_repo = PortalCredentialRepository(db)
    credential = await cred_repo.get_by_student_and_portal(
        web_session.student_id, "doctus"
    )
    is_syncing, last_err = await get_sync_state(db, web_session.student_id)
    state, is_stale, last_sync, trust, err_code = _compute_portal_state(
        is_syncing=is_syncing,
        last_err=last_err,
        credential=credential,
    )
    return {
        "state": state,
        "last_successful_sync_at": last_sync,
        "is_stale": is_stale,
        "binding_trust_level": trust,
        "last_error_code": err_code,
    }


@router.post("/connect")
async def connect_portal(
    payload: PortalConnectRequest,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_csrf)],
) -> dict[str, Any]:
    """Authenticate and bind the pilot student's verified Doctus portal account."""
    _set_no_store(response)

    if not settings.portal_sync_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error_code": "PORTAL_SYNC_DISABLED"},
        )

    clean_roll = payload.roll_number.strip().upper()
    clean_password = payload.password
    if not _ROLL_PATTERN.match(clean_roll):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error_code": "INVALID_ROLL_NUMBER"},
        )
    if not clean_password or not clean_password.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error_code": "INVALID_PASSWORD"},
        )

    # Persistent PostgreSQL-backed rate limit (fails closed with 503 on DB outage)
    await check_persistent_limit(
        db,
        bucket_key=student_bucket_key("portal_auth", web_session.student_id),
        max_requests=PORTAL_AUTH_MAX_REQUESTS,
        window_seconds=PORTAL_AUTH_WINDOW_SECONDS,
    )

    # Guardrail 3: Verify submitted roll number against independently provisioned hash
    student_repo = StudentRepository(db)
    student = await student_repo.get_by_id(web_session.student_id)
    if student is None or not student.verified_roll_hash:
        audit = AuditService(db)
        await audit.log_portal_identity_mismatch(
            student_id=web_session.student_id,
            reason_code="verified_roll_not_provisioned",
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error_code": "IDENTITY_VERIFICATION_REQUIRED"},
        )

    submitted_hash = _hash_roll(clean_roll)
    if not hmac.compare_digest(submitted_hash, student.verified_roll_hash):
        audit = AuditService(db)
        await audit.log_portal_identity_mismatch(
            student_id=web_session.student_id,
            reason_code="roll_number_mismatch",
        )
        await db.commit()
        log_event(
            logger,
            logging.WARNING,
            "portal_identity_mismatch",
            student_id=str(web_session.student_id),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error_code": "IDENTITY_MISMATCH"},
        )

    # Close read transaction before acquiring cross-worker lease & calling Doctus
    await db.commit()

    lease = await acquire_sync_lease(db, web_session.student_id)
    if lease is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error_code": "SYNC_IN_PROGRESS"},
        )

    release_err: str | None = None
    clear_err = False
    try:
        async with lease_renewal_heartbeat(async_session_factory, lease):
            async with DoctusAdapter() as adapter:
                try:
                    await adapter.login(clean_roll, clean_password)
                except DoctusLoginError as exc:
                    now = datetime.now(UTC)
                    is_rej = bool(getattr(exc, "is_credential_rejection", False))
                    cred_repo = PortalCredentialRepository(db)
                    audit = AuditService(db)
                    if is_rej:
                        release_err = "INVALID_CREDENTIALS"
                        # Preserve existing valid credentials status on failed re-auth
                        existing = await cred_repo.get_by_student_and_portal(
                            web_session.student_id, "doctus"
                        )
                        if existing is not None:
                            await cred_repo.update_status(
                                web_session.student_id,
                                "doctus",
                                status=existing.status,
                                last_auth_failure_at=now,
                            )
                        await audit.log_portal_auth_failed(
                            student_id=web_session.student_id,
                            reason_code="invalid_credentials",
                        )
                        await db.commit()
                        log_event(
                            logger,
                            logging.WARNING,
                            "portal_connect_rejected",
                            student_id=str(web_session.student_id),
                        )
                        raise HTTPException(
                            status_code=status.HTTP_401_UNAUTHORIZED,
                            detail={"error_code": "INVALID_CREDENTIALS"},
                        ) from exc

                    release_err = "PORTAL_UNAVAILABLE"
                    await audit.log_portal_auth_failed(
                        student_id=web_session.student_id,
                        reason_code="portal_unavailable",
                    )
                    await db.commit()
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail={"error_code": "PORTAL_UNAVAILABLE"},
                    ) from exc
                except DoctusAdapterError as exc:
                    release_err = "PORTAL_UNAVAILABLE"
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail={"error_code": "PORTAL_UNAVAILABLE"},
                    ) from exc

                # Auth succeeded! Persist encrypted credential and reuse live session for initial sync
                now = datetime.now(UTC)
                config = FernetCredentialConfig.from_settings(
                    settings.portal_credential_encryption_key
                )
                store = FernetCredentialStore(db, config)
                await store.save_credential(
                    student_id=web_session.student_id,
                    portal="doctus",
                    roll_number=clean_roll,
                    password=clean_password,
                    status=PortalCredentialStatus.CONNECTED.value,
                    connected_at=now,
                    last_successful_auth_at=now,
                    binding_trust_level="verified",
                )
                audit = AuditService(db)
                await audit.log_portal_connected(
                    student_id=web_session.student_id,
                    binding_trust_level="verified",
                )
                await db.commit()

                sync_error_code: str | None = None
                sync_succeeded = False
                try:
                    sync_service = PortalSyncService(db)
                    sync_res = await sync_service.sync_attendance_with_session(
                        web_session.student_id, adapter, lease=lease
                    )
                    sync_succeeded = sync_res.success
                    if sync_succeeded:
                        clear_err = True
                except PortalSyncLeaseLostError:
                    sync_error_code = "LEASE_LOST"
                    release_err = "LEASE_LOST"
                except (PortalSyncError, PortalLoginError):
                    sync_error_code = "INITIAL_SYNC_FAILED"
                    release_err = "INITIAL_SYNC_FAILED"
    finally:
        await release_sync_lease(
            db, lease, error_code=release_err, clear_error=clear_err
        )

    log_event(
        logger,
        logging.INFO,
        "portal_connected",
        student_id=str(web_session.student_id),
        binding_trust_level="verified",
    )
    return {
        "state": "CONNECTED" if sync_succeeded or not sync_error_code else "SYNC_FAILED",
        "binding_trust_level": "verified",
        "initial_sync_succeeded": sync_succeeded,
        "last_error_code": sync_error_code,
    }


@router.post("/sync")
async def trigger_manual_sync(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_csrf)],
) -> dict[str, Any]:
    """Manually synchronize attendance from the connected Doctus portal."""
    _set_no_store(response)

    if not settings.portal_sync_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error_code": "PORTAL_SYNC_DISABLED"},
        )

    is_syncing, _ = await get_sync_state(db, web_session.student_id)
    if is_syncing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error_code": "SYNC_IN_PROGRESS"},
        )

    await check_persistent_limit(
        db,
        bucket_key=student_bucket_key("portal_sync", web_session.student_id),
        max_requests=PORTAL_SYNC_MAX_REQUESTS,
        window_seconds=PORTAL_SYNC_WINDOW_SECONDS,
    )

    sync_service = PortalSyncService(db)
    try:
        result = await sync_service.sync_attendance(web_session.student_id)
    except PortalSyncConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error_code": "SYNC_IN_PROGRESS"},
        ) from exc
    except PortalSyncLeaseLostError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error_code": "SYNC_IN_PROGRESS"},
        ) from exc
    except PortalCredentialsMissingError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error_code": "NOT_CONNECTED"},
        ) from exc
    except PortalLoginError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error_code": "RECONNECT_REQUIRED"},
        ) from exc
    except PortalSyncError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error_code": "PORTAL_UNAVAILABLE"},
        ) from exc

    log_event(
        logger,
        logging.INFO,
        "portal_manual_sync_ok",
        student_id=str(web_session.student_id),
        count=result.subject_count,
    )
    return {
        "state": "CONNECTED",
        "captured_at": result.captured_at,
        "overall_percentage": result.overall_percentage,
        "subject_count": result.subject_count,
    }


@router.post("/disconnect")
async def disconnect_portal(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_csrf)],
) -> dict[str, Any]:
    """Delete stored portal credentials while preserving historical snapshots."""
    _set_no_store(response)
    lease = await acquire_sync_lease(db, web_session.student_id)
    if lease is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error_code": "SYNC_IN_PROGRESS"},
        )
    try:
        cred_repo = PortalCredentialRepository(db)
        await cred_repo.delete(web_session.student_id, "doctus")
        audit = AuditService(db)
        await audit.log_portal_disconnected(student_id=web_session.student_id)
        await db.commit()
    finally:
        await release_sync_lease(db, lease, clear_error=True)

    log_event(
        logger,
        logging.INFO,
        "portal_disconnected",
        student_id=str(web_session.student_id),
    )
    return {"state": "NOT_CONNECTED", "ok": True}
