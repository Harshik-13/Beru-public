"""Comprehensive Phase 2 tests: PostgreSQL sync leases, fencing, & persistent rate limiting.

Runs against the local PostgreSQL database with temporary synthetic student rows
cleaned up in `finally`. Zero real credentials, zero network calls.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.v1.portal import router as portal_router
from app.core.config import settings
from app.core.database import normalize_database_url_and_connect_args
from app.integrations.portal.sync_lease import (
    PortalSyncLease,
    PortalSyncLeaseLostError,
    acquire_sync_lease,
    get_sync_state,
    release_sync_lease,
    renew_sync_lease,
    sanitize_sync_error_code,
    verify_sync_lease,
)
from app.integrations.portal.sync_service import PortalSyncService
from app.models.student import Student
from app.security.persistent_rate_limit import (
    check_persistent_limit,
    cleanup_expired_rate_limits,
    hmac_ip_pseudonym,
    student_bucket_key,
)
from app.security.web_auth import (
    AuthenticatedWebSession,
    get_db,
    require_csrf,
    require_web_session,
)


def _make_session_factory() -> tuple[async_sessionmaker[AsyncSession], object]:
    url, connect_args = normalize_database_url_and_connect_args(settings.database_url)
    eng = create_async_engine(url, connect_args=connect_args, pool_size=5, max_overflow=5)
    return async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False), eng


async def _create_temp_student(sf: async_sessionmaker[AsyncSession]) -> object:
    sid = uuid4()
    async with sf() as db:
        db.add(Student(id=sid, name=f"Phase2Test-{str(sid)[:8]}"))
        await db.commit()
    return sid


async def _delete_temp_students(sf: async_sessionmaker[AsyncSession], sids: list[object]) -> None:
    if not sids:
        return
    async with sf() as db:
        for sid in sids:
            await db.execute(text("DELETE FROM students WHERE id = :sid"), {"sid": sid})
        await db.commit()


def test_sanitize_sync_error_code_blocks_raw_secrets_and_html() -> None:
    assert sanitize_sync_error_code("invalid_credentials") == "INVALID_CREDENTIALS"
    assert sanitize_sync_error_code(None) is None
    assert sanitize_sync_error_code("<html>password=DUMMY_SECRET</html>") == "SYNC_FAILED"
    assert sanitize_sync_error_code("OperationalError: connection leaked") == "SYNC_FAILED"


def test_hmac_ip_pseudonym_is_stable_and_hides_raw_ip() -> None:
    raw_ip = "203.0.113.42"
    p1 = hmac_ip_pseudonym(raw_ip, secret_key="phase2-secret-key-min-32-bytes-long")
    p2 = hmac_ip_pseudonym(raw_ip, secret_key="phase2-secret-key-min-32-bytes-long")
    p3 = hmac_ip_pseudonym("203.0.113.99", secret_key="phase2-secret-key-min-32-bytes-long")
    assert p1 == p2
    assert p1 != p3
    assert raw_ip not in p1


@pytest.mark.asyncio
async def test_pg_concurrent_sync_leases_isolation_renewal_crash_and_fencing() -> None:
    sf, eng = _make_session_factory()
    s1 = await _create_temp_student(sf)
    s2 = await _create_temp_student(sf)
    try:
        # 1. Concurrent acquisition for SAME student -> exactly 1 succeeds
        async def _try_acquire(sid: object) -> PortalSyncLease | None:
            async with sf() as db:
                return await acquire_sync_lease(db, sid, ttl_seconds=60)  # type: ignore[arg-type]

        r_a, r_b = await asyncio.gather(_try_acquire(s1), _try_acquire(s1))
        acquired = [r for r in (r_a, r_b) if r is not None]
        assert len(acquired) == 1
        lease1 = acquired[0]
        assert lease1.fencing_generation == 1

        # 2. Different student acquires independently
        lease_s2 = await _try_acquire(s2)
        assert lease_s2 is not None
        assert lease_s2.student_id == s2

        # 3. DB-backed sync state reflects active lease
        async with sf() as db:
            is_syncing, err = await get_sync_state(db, s1)  # type: ignore[arg-type]
        assert is_syncing is True
        assert err is None

        # 4. Renewal succeeds for active owner
        async with sf() as db:
            renewed = await renew_sync_lease(db, lease1, ttl_seconds=120)
        assert renewed is not None
        assert renewed.fencing_generation == 1
        assert renewed.lease_expires_at >= lease1.lease_expires_at

        # 5. Simulate process crash -> lease expired in DB
        async with sf() as db:
            await db.execute(
                text(
                    "UPDATE portal_sync_state SET lease_expires_at = now() - interval '5 seconds' "
                    "WHERE student_id = :sid"
                ),
                {"sid": s1},
            )
            await db.commit()

        # 6. Recovery worker reclaims lease with monotonically higher fencing_generation
        lease2 = await _try_acquire(s1)
        assert lease2 is not None
        assert lease2.fencing_generation == 2
        assert lease2.owner_token != lease1.owner_token

        # 7. Stale worker (lease1) fails verification AND cannot release lease2
        async with sf() as db:
            assert await verify_sync_lease(db, lease1, commit=True) is False
            assert await verify_sync_lease(db, lease2, commit=True) is True
            released_stale = await release_sync_lease(db, lease1, error_code="STALE_ERR")
            assert released_stale is False

        # 8. Active worker (lease2) still holds lease, releases cleanly with sanitized error
        async with sf() as db:
            is_syncing_after, _ = await get_sync_state(db, s1)  # type: ignore[arg-type]
            assert is_syncing_after is True
            assert await release_sync_lease(db, lease2, error_code="raw secret boom") is True
            is_syncing_done, err_done = await get_sync_state(db, s1)  # type: ignore[arg-type]
            assert is_syncing_done is False
            assert err_done == "SYNC_FAILED"

        async with sf() as db:
            assert await release_sync_lease(db, lease_s2, clear_error=True) is True
    finally:
        await _delete_temp_students(sf, [s1, s2])
        await eng.dispose()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_stale_worker_cannot_commit_attendance_snapshot() -> None:
    fake_db = MagicMock()
    fake_db.rollback = AsyncMock()
    fake_db.commit = AsyncMock()
    svc = PortalSyncService(fake_db)
    svc._persist_attendance = AsyncMock()  # type: ignore[method-assign]

    adapter = MagicMock()
    adapter.get_attendance_and_semesters = AsyncMock(
        return_value=(MagicMock(semester_id="2026-1", subjects=[]), [])
    )
    stale_lease = PortalSyncLease(
        student_id=uuid4(),
        owner_token=uuid4(),
        fencing_generation=1,
        lease_expires_at=datetime.now(UTC),
    )
    with patch(
        "app.integrations.portal.sync_service.verify_sync_lease",
        new=AsyncMock(return_value=False),
    ):
        with pytest.raises(PortalSyncLeaseLostError):
            await svc.sync_attendance_with_session(
                stale_lease.student_id, adapter, lease=stale_lease
            )
    svc._persist_attendance.assert_not_awaited()
    fake_db.commit.assert_not_awaited()
    fake_db.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_persistent_rate_limit_concurrency_restart_and_cleanup() -> None:
    sf, eng = _make_session_factory()
    key = f"phase2_rl_test:{uuid4()}"
    try:
        # 5 concurrent requests against limit=3 -> exactly 3 allowed, 2 get 429
        async def _hit() -> int:
            async with sf() as db:
                try:
                    await check_persistent_limit(
                        db, bucket_key=key, max_requests=3, window_seconds=60
                    )
                    return 200
                except HTTPException as exc:
                    return exc.status_code

        results = await asyncio.gather(*[_hit() for _ in range(5)])
        assert results.count(200) == 3
        assert results.count(429) == 2

        # Fresh session (simulating app restart) still sees persisted exhausted limit
        assert await _hit() == 429

        # Expire bucket and confirm reset + cleanup works
        async with sf() as db:
            await db.execute(
                text(
                    "UPDATE rate_limit_buckets SET expires_at = now() - interval '1 second' "
                    "WHERE bucket_key = :k"
                ),
                {"k": key},
            )
            await db.commit()
            deleted = await cleanup_expired_rate_limits(db)
            assert deleted >= 1

        assert await _hit() == 200
    finally:
        async with sf() as db:
            await db.execute(text("DELETE FROM rate_limit_buckets WHERE bucket_key = :k"), {"k": key})
            await db.commit()
        await eng.dispose()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_rate_limit_fails_closed_503_on_database_outage() -> None:
    broken_db = MagicMock()
    broken_db.execute = AsyncMock(side_effect=RuntimeError("db down"))
    broken_db.rollback = AsyncMock()
    with pytest.raises(HTTPException) as exc_info:
        await check_persistent_limit(
            broken_db,
            bucket_key=student_bucket_key("portal_auth", uuid4()),
            max_requests=5,
            window_seconds=3600,
        )
    assert exc_info.value.status_code == 503
    assert exc_info.value.detail == {"error_code": "RATE_LIMIT_UNAVAILABLE"}


@pytest.mark.asyncio
async def test_disconnect_blocked_while_sync_lease_held() -> None:
    sf, eng = _make_session_factory()
    sid = await _create_temp_student(sf)
    try:
        async with sf() as db:
            lease = await acquire_sync_lease(db, sid, ttl_seconds=60)  # type: ignore[arg-type]
        assert lease is not None

        web_sess = AuthenticatedWebSession(
            session_id=uuid4(),
            user_id=uuid4(),
            student_id=sid,  # type: ignore[arg-type]
            token_hash="th",
            csrf_token_hash="ch",
            display_name="Pilot",
            email_normalized="pilot@vnrvjiet.in",
        )
        app = FastAPI()
        app.include_router(portal_router)

        async def _override_db() -> object:
            async with sf() as db:
                yield db

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[require_web_session] = lambda: web_sess
        app.dependency_overrides[require_csrf] = lambda: web_sess

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="https://beru.example.invalid"
        ) as client:
            resp = await client.post("/api/v1/portal/disconnect")
        assert resp.status_code == 409
        assert resp.json()["detail"]["error_code"] == "SYNC_IN_PROGRESS"

        async with sf() as db:
            await release_sync_lease(db, lease, clear_error=True)
    finally:
        await _delete_temp_students(sf, [sid])
        await eng.dispose()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_sync_attendance_releases_lease_on_cancellation() -> None:
    sid = uuid4()
    lease = PortalSyncLease(
        student_id=sid,
        owner_token=uuid4(),
        fencing_generation=1,
        lease_expires_at=datetime.now(UTC),
    )
    fake_db = MagicMock()
    svc = PortalSyncService(fake_db)
    svc._sync_attendance_unlocked = AsyncMock(side_effect=asyncio.CancelledError())  # type: ignore[method-assign]

    mock_release = AsyncMock(return_value=True)
    fake_ctx = AsyncMock()
    fake_ctx.__aenter__ = AsyncMock(return_value=MagicMock())
    fake_ctx.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("app.integrations.portal.sync_service.acquire_sync_lease", new=AsyncMock(return_value=lease)),
        patch("app.integrations.portal.sync_service.release_sync_lease", new=mock_release),
        patch("app.integrations.portal.sync_service.async_session_factory", return_value=fake_ctx),
    ):
        with pytest.raises(asyncio.CancelledError):
            await svc.sync_attendance(sid)

    mock_release.assert_awaited_once()
    assert mock_release.call_args.kwargs.get("error_code") == "SYNC_CANCELLED"
