"""PostgreSQL-backed per-student portal synchronization lease & status state.

Guarantees:
- UUID-keyed row in `portal_sync_state` (zero hash-collision risk).
- Atomic lease acquisition with monotonically increasing `fencing_generation`.
- Zero database connections/transactions held during external Doctus HTTP calls.
- Ownership (`owner_token` + `fencing_generation`) verified before renewing,
  committing attendance snapshots, or releasing leases so stale workers cannot
  corrupt state or snapshots.
- Only allowlisted sanitized error codes are ever persisted.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger("beru.portal.lease")

DEFAULT_LEASE_TTL_SECONDS = 180
DEFAULT_RENEW_INTERVAL_SECONDS = 45

ALLOWED_SYNC_ERROR_CODES: frozenset[str] = frozenset(
    {
        "CREDENTIAL_DECRYPTION_FAILED",
        "INVALID_CREDENTIALS",
        "PORTAL_UNAVAILABLE",
        "INITIAL_SYNC_FAILED",
        "SYNC_FAILED",
        "SYNC_CANCELLED",
        "LEASE_LOST",
        "RECONNECT_REQUIRED",
    }
)


def sanitize_sync_error_code(error_code: str | None) -> str | None:
    """Return an allowlisted uppercase error code or None (never stores raw text)."""
    if not error_code:
        return None
    normalized = error_code.strip().upper()
    if normalized in ALLOWED_SYNC_ERROR_CODES:
        return normalized
    return "SYNC_FAILED"


@dataclass(frozen=True, slots=True)
class PortalSyncLease:
    student_id: UUID
    owner_token: UUID
    fencing_generation: int
    lease_expires_at: datetime


class PortalSyncLeaseLostError(RuntimeError):
    """Raised when a worker no longer owns the active fencing generation."""


async def acquire_sync_lease(
    session: AsyncSession,
    student_id: UUID,
    *,
    ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
) -> PortalSyncLease | None:
    """Atomically acquire a per-student sync lease and bump `fencing_generation`."""
    owner_token = uuid4()
    stmt = text(
        """
        INSERT INTO portal_sync_state (
            student_id, owner_token, fencing_generation, lease_expires_at, updated_at
        )
        VALUES (
            :student_id, :owner_token, 1, now() + make_interval(secs => :ttl_secs), now()
        )
        ON CONFLICT (student_id) DO UPDATE
        SET owner_token = EXCLUDED.owner_token,
            fencing_generation = portal_sync_state.fencing_generation + 1,
            lease_expires_at = EXCLUDED.lease_expires_at,
            updated_at = now()
        WHERE portal_sync_state.lease_expires_at IS NULL
           OR portal_sync_state.lease_expires_at < now()
        RETURNING owner_token, fencing_generation, lease_expires_at
        """
    )
    res = await session.execute(
        stmt,
        {
            "student_id": student_id,
            "owner_token": owner_token,
            "ttl_secs": float(ttl_seconds),
        },
    )
    row = res.first()
    await session.commit()
    if row is None:
        return None
    return PortalSyncLease(
        student_id=student_id,
        owner_token=row.owner_token,
        fencing_generation=int(row.fencing_generation),
        lease_expires_at=row.lease_expires_at,
    )


async def renew_sync_lease(
    session: AsyncSession,
    lease: PortalSyncLease,
    *,
    ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
) -> PortalSyncLease | None:
    """Extend an active lease only if `owner_token` and `fencing_generation` match."""
    stmt = text(
        """
        UPDATE portal_sync_state
        SET lease_expires_at = now() + make_interval(secs => :ttl_secs),
            updated_at = now()
        WHERE student_id = :student_id
          AND owner_token = :owner_token
          AND fencing_generation = :fencing_generation
          AND lease_expires_at >= now()
        RETURNING lease_expires_at
        """
    )
    res = await session.execute(
        stmt,
        {
            "student_id": lease.student_id,
            "owner_token": lease.owner_token,
            "fencing_generation": lease.fencing_generation,
            "ttl_secs": float(ttl_seconds),
        },
    )
    row = res.first()
    await session.commit()
    if row is None:
        return None
    return PortalSyncLease(
        student_id=lease.student_id,
        owner_token=lease.owner_token,
        fencing_generation=lease.fencing_generation,
        lease_expires_at=row.lease_expires_at,
    )


async def verify_sync_lease(
    session: AsyncSession,
    lease: PortalSyncLease,
    *,
    commit: bool = False,
) -> bool:
    """Check inside the caller's transaction that this lease still fences writes."""
    stmt = text(
        """
        SELECT 1
        FROM portal_sync_state
        WHERE student_id = :student_id
          AND owner_token = :owner_token
          AND fencing_generation = :fencing_generation
          AND lease_expires_at >= now()
        FOR UPDATE
        """
    )
    res = await session.execute(
        stmt,
        {
            "student_id": lease.student_id,
            "owner_token": lease.owner_token,
            "fencing_generation": lease.fencing_generation,
        },
    )
    owned = res.first() is not None
    if commit:
        await session.commit()
    return owned


async def release_sync_lease(
    session: AsyncSession,
    lease: PortalSyncLease,
    *,
    error_code: str | None = None,
    clear_error: bool = False,
) -> bool:
    """Release the lease strictly if `owner_token` and `fencing_generation` match."""
    safe_err = sanitize_sync_error_code(error_code)
    if clear_error:
        stmt = text(
            """
            UPDATE portal_sync_state
            SET owner_token = NULL,
                lease_expires_at = NULL,
                last_error_code = NULL,
                updated_at = now()
            WHERE student_id = :student_id
              AND owner_token = :owner_token
              AND fencing_generation = :fencing_generation
            """
        )
        params = {
            "student_id": lease.student_id,
            "owner_token": lease.owner_token,
            "fencing_generation": lease.fencing_generation,
        }
    elif safe_err is not None:
        stmt = text(
            """
            UPDATE portal_sync_state
            SET owner_token = NULL,
                lease_expires_at = NULL,
                last_error_code = :error_code,
                updated_at = now()
            WHERE student_id = :student_id
              AND owner_token = :owner_token
              AND fencing_generation = :fencing_generation
            """
        )
        params = {
            "student_id": lease.student_id,
            "owner_token": lease.owner_token,
            "fencing_generation": lease.fencing_generation,
            "error_code": safe_err,
        }
    else:
        stmt = text(
            """
            UPDATE portal_sync_state
            SET owner_token = NULL,
                lease_expires_at = NULL,
                updated_at = now()
            WHERE student_id = :student_id
              AND owner_token = :owner_token
              AND fencing_generation = :fencing_generation
            """
        )
        params = {
            "student_id": lease.student_id,
            "owner_token": lease.owner_token,
            "fencing_generation": lease.fencing_generation,
        }
    res = await session.execute(stmt, params)
    await session.commit()
    return bool(getattr(res, "rowcount", 0))


async def get_sync_state(
    session: AsyncSession,
    student_id: UUID,
) -> tuple[bool, str | None]:
    """Return `(is_syncing, sanitized_last_error_code)` from PostgreSQL."""
    stmt = text(
        """
        SELECT lease_expires_at, last_error_code
        FROM portal_sync_state
        WHERE student_id = :student_id
        """
    )
    res = await session.execute(stmt, {"student_id": student_id})
    row = res.first()
    if row is None:
        return False, None
    exp = row.lease_expires_at
    if exp is not None and exp.tzinfo is None:
        exp = exp.replace(tzinfo=UTC)
    is_syncing = bool(exp is not None and exp >= datetime.now(UTC))
    safe_err = sanitize_sync_error_code(row.last_error_code)
    return is_syncing, safe_err


async def set_sync_error_code(
    session: AsyncSession,
    student_id: UUID,
    error_code: str | None,
) -> None:
    """Persist a sanitized error code (or clear it) without disturbing active leases."""
    safe_err = sanitize_sync_error_code(error_code)
    stmt = text(
        """
        INSERT INTO portal_sync_state (
            student_id, owner_token, fencing_generation, lease_expires_at, last_error_code, updated_at
        )
        VALUES (:student_id, NULL, 0, NULL, :error_code, now())
        ON CONFLICT (student_id) DO UPDATE
        SET last_error_code = EXCLUDED.last_error_code,
            updated_at = now()
        """
    )
    await session.execute(
        stmt, {"student_id": student_id, "error_code": safe_err}
    )
    await session.commit()


@asynccontextmanager
async def lease_renewal_heartbeat(
    session_factory: async_sessionmaker[AsyncSession],
    lease: PortalSyncLease,
    *,
    ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
    interval_seconds: int = DEFAULT_RENEW_INTERVAL_SECONDS,
) -> AsyncIterator[None]:
    """Periodically renew a lease in the background using short-lived DB sessions."""
    stop_event = asyncio.Event()

    async def _loop() -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
                return
            except TimeoutError:
                pass
            try:
                async with session_factory() as renew_db:
                    renewed = await renew_sync_lease(
                        renew_db, lease, ttl_seconds=ttl_seconds
                    )
                if renewed is None:
                    logger.warning(
                        "portal_sync_lease_renew_lost student_id=%s gen=%s",
                        lease.student_id,
                        lease.fencing_generation,
                    )
                    return
            except Exception:
                logger.warning(
                    "portal_sync_lease_renew_error student_id=%s",
                    lease.student_id,
                )

    task = asyncio.create_task(_loop())
    try:
        yield
    finally:
        stop_event.set()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
