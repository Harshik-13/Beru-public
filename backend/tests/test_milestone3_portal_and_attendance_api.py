"""Milestone 3 tests for Portal connection/sync/disconnect and Attendance/Calculator APIs.

Uses mocked DB repos and mocked DoctusAdapter. Zero network, zero real credentials.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

from app.api.v1.attendance import router as attendance_router
from app.api.v1.portal import router as portal_router
from app.core.config import settings
from app.integrations.portal.doctus import DoctusLoginError
from app.integrations.portal.sync_lease import PortalSyncLease
from app.models.portal_credential import PortalCredentialStatus
from app.security.web_auth import (
    AuthenticatedWebSession,
    get_db,
    require_csrf,
    require_web_session,
)

TEST_HMAC_KEY = "test-portal-hmac-key-at-least-32-bytes-long!"  # noqa: S105
TEST_ROLL = "25DUMMY007"
TEST_PASS = "SYNTH_PORTAL_PASS_M3_99"  # noqa: S105


def _hmac_roll(roll: str) -> str:
    return hmac.new(
        TEST_HMAC_KEY.encode("utf-8"),
        f"doctus:{roll.strip().upper()}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _make_app(session_obj: AuthenticatedWebSession, fake_db: Any) -> FastAPI:
    app = FastAPI()

    @app.exception_handler(RequestValidationError)
    async def _safe_val_err(request: Any, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": {"error_code": "INVALID_INPUT"}})

    app.include_router(portal_router)
    app.include_router(attendance_router)
    app.dependency_overrides[get_db] = lambda: fake_db
    app.dependency_overrides[require_web_session] = lambda: session_obj
    app.dependency_overrides[require_csrf] = lambda: session_obj
    return app


def _make_snapshot(student_id: Any, att: int = 35, cond: int = 45) -> SimpleNamespace:
    sub_below = SimpleNamespace(
        subject_code="MATH101",
        subject_name="Mathematics",
        cumulative_attended=14,
        cumulative_conducted=20,
        monthly_period="December 2026",
        monthly_attended=4,
        monthly_conducted=6,
        monthly_percentage=lambda: (4 / 6) * 100.0,
    )
    sub_above = SimpleNamespace(
        subject_code="CS101",
        subject_name="Programming",
        cumulative_attended=21,
        cumulative_conducted=25,
        monthly_period="December 2026",
        monthly_attended=6,
        monthly_conducted=6,
        monthly_percentage=lambda: 100.0,
    )
    return SimpleNamespace(
        id=uuid4(),
        student_id=student_id,
        captured_at=datetime.now(UTC),
        semester_id="SEM3",
        overall_attended=att,
        overall_conducted=cond,
        subjects=[sub_above, sub_below],
    )


@pytest.mark.asyncio
async def test_portal_connect_enforces_guardrail3_identity_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "portal_sync_enabled", True)
    monkeypatch.setattr(settings, "portal_identity_hmac_key", TEST_HMAC_KEY)
    monkeypatch.setattr(settings, "portal_credential_encryption_key", Fernet.generate_key().decode())

    sid = uuid4()
    web_sess = AuthenticatedWebSession(
        session_id=uuid4(),
        user_id=uuid4(),
        student_id=sid,
        token_hash="th",
        csrf_token_hash="ch",
        display_name="Pilot",
        email_normalized="pilot@vnrvjiet.in",
    )
    student_rec = SimpleNamespace(id=sid, verified_roll_hash=None, attendance_target=75.0)
    audits: list[tuple[str, str]] = []
    fake_db = MagicMock()
    fake_db.commit = AsyncMock()

    class _FakeStudentRepo:
        def __init__(self, db: Any) -> None:
            pass

        async def get_by_id(self, s_id: Any) -> Any:
            return student_rec

    class _FakeAudit:
        def __init__(self, db: Any) -> None:
            pass

        async def log_portal_identity_mismatch(self, *, student_id: Any, reason_code: str) -> None:
            audits.append(("mismatch", reason_code))

    app = _make_app(web_sess, fake_db)
    with (
        patch("app.api.v1.portal.StudentRepository", _FakeStudentRepo),
        patch("app.api.v1.portal.AuditService", _FakeAudit),
        patch("app.api.v1.portal.DoctusAdapter") as mock_doctus_cls,
        patch("app.api.v1.portal.check_persistent_limit", new=AsyncMock(return_value=None)),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="https://beru.example.invalid"
        ) as client:
            # 1. Missing verified_roll_hash -> 403, Doctus never called
            r1 = await client.post(
                "/api/v1/portal/connect",
                json={"roll_number": TEST_ROLL, "password": TEST_PASS},
            )
            assert r1.status_code == 403
            assert r1.json()["detail"]["error_code"] == "IDENTITY_VERIFICATION_REQUIRED"
            mock_doctus_cls.assert_not_called()

            # 2. Wrong roll number vs verified_roll_hash -> 403, Doctus never called
            student_rec.verified_roll_hash = _hmac_roll(TEST_ROLL)
            r2 = await client.post(
                "/api/v1/portal/connect",
                json={"roll_number": "25WRONG999", "password": TEST_PASS},
            )
            assert r2.status_code == 403
            assert r2.json()["detail"]["error_code"] == "IDENTITY_MISMATCH"
            mock_doctus_cls.assert_not_called()

            # 3. Malformed payload never echoes password
            r3 = await client.post(
                "/api/v1/portal/connect",
                json={"roll_number": "X", "password": TEST_PASS},
            )
            assert r3.status_code == 400
            assert TEST_PASS not in r3.text

    assert len(audits) == 2


@pytest.mark.asyncio
async def test_portal_connect_single_login_failure_preserves_cred_and_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "portal_sync_enabled", True)
    monkeypatch.setattr(settings, "portal_identity_hmac_key", TEST_HMAC_KEY)
    monkeypatch.setattr(settings, "portal_credential_encryption_key", Fernet.generate_key().decode())

    sid = uuid4()
    web_sess = AuthenticatedWebSession(
        session_id=uuid4(),
        user_id=uuid4(),
        student_id=sid,
        token_hash="th",
        csrf_token_hash="ch",
        display_name="Pilot",
        email_normalized="pilot@vnrvjiet.in",
    )
    student_rec = SimpleNamespace(
        id=sid,
        verified_roll_hash=_hmac_roll(TEST_ROLL),
        attendance_target=75.0,
    )
    cred_store_state: dict[str, Any] = {"row": None}
    fake_db = MagicMock()
    fake_db.commit = AsyncMock()

    class _FakeStudentRepo:
        def __init__(self, db: Any) -> None:
            pass

        async def get_by_id(self, s_id: Any) -> Any:
            return student_rec

    class _FakeCredRepo:
        def __init__(self, db: Any) -> None:
            pass

        async def get_by_student_and_portal(self, s_id: Any, portal: str) -> Any:
            return cred_store_state["row"]

        async def update_status(self, s_id: Any, portal: str, status: str, last_auth_failure_at: Any = None) -> bool:
            if cred_store_state["row"]:
                cred_store_state["row"].status = status
                cred_store_state["row"].last_auth_failure_at = last_auth_failure_at
            return True

        async def delete(self, s_id: Any, portal: str) -> None:
            cred_store_state["row"] = None

    class _FakeFernetStore:
        def __init__(self, db: Any, cfg: Any) -> None:
            pass

        async def save_credential(self, **kw: Any) -> None:
            cred_store_state["row"] = SimpleNamespace(
                student_id=kw["student_id"],
                portal=kw["portal"],
                status=kw["status"],
                binding_trust_level=kw["binding_trust_level"],
                last_sync_at=datetime.now(UTC),
                last_auth_failure_at=None,
            )

    class _FakeAudit:
        def __init__(self, db: Any) -> None:
            pass

        async def log_portal_connected(self, **kw: Any) -> None:
            pass

        async def log_portal_disconnected(self, **kw: Any) -> None:
            pass

        async def log_portal_auth_failed(self, **kw: Any) -> None:
            pass

    mock_adapter = MagicMock()
    mock_adapter.login = AsyncMock(return_value=MagicMock())
    mock_sync_svc = MagicMock()
    mock_sync_svc.sync_attendance_with_session = AsyncMock(
        return_value=SimpleNamespace(success=True, subject_count=6, overall_percentage=77.78)
    )

    app = _make_app(web_sess, fake_db)
    fake_lease = PortalSyncLease(
        student_id=sid,
        owner_token=uuid4(),
        fencing_generation=1,
        lease_expires_at=datetime.now(UTC),
    )
    with (
        patch("app.api.v1.portal.StudentRepository", _FakeStudentRepo),
        patch("app.api.v1.portal.PortalCredentialRepository", _FakeCredRepo),
        patch("app.api.v1.portal.FernetCredentialStore", _FakeFernetStore),
        patch("app.api.v1.portal.AuditService", _FakeAudit),
        patch("app.api.v1.portal.PortalSyncService", return_value=mock_sync_svc),
        patch("app.api.v1.portal.DoctusAdapter") as mock_doctus_cls,
        patch("app.api.v1.portal.check_persistent_limit", new=AsyncMock(return_value=None)),
        patch("app.api.v1.portal.acquire_sync_lease", new=AsyncMock(return_value=fake_lease)),
        patch("app.api.v1.portal.release_sync_lease", new=AsyncMock(return_value=True)),
        patch("app.api.v1.portal.get_sync_state", new=AsyncMock(return_value=(False, None))),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="https://beru.example.invalid"
        ) as client:
            mock_doctus_cls.return_value.__aenter__ = AsyncMock(return_value=mock_adapter)
            mock_doctus_cls.return_value.__aexit__ = AsyncMock(return_value=None)

            # 1. Valid connect uses 1 login + reuses session for initial sync
            ok_resp = await client.post(
                "/api/v1/portal/connect",
                json={"roll_number": TEST_ROLL, "password": TEST_PASS},
            )
            assert ok_resp.status_code == 200
            assert ok_resp.json()["binding_trust_level"] == "verified"
            assert ok_resp.json()["initial_sync_succeeded"] is True
            assert mock_adapter.login.await_count == 1
            assert mock_sync_svc.sync_attendance_with_session.await_count == 1
            assert TEST_PASS not in ok_resp.text
            assert TEST_ROLL not in ok_resp.text

            # 2. Failed re-auth leaves existing CONNECTED status intact
            mock_adapter.login = AsyncMock(
                side_effect=DoctusLoginError("Invalid", is_credential_rejection=True)
            )
            fail_resp = await client.post(
                "/api/v1/portal/connect",
                json={"roll_number": TEST_ROLL, "password": "WRONG_DUMMY_PASSWORD"},
            )
            assert fail_resp.status_code == 401
            assert cred_store_state["row"].status == PortalCredentialStatus.CONNECTED.value

            # 3. Sync conflict when student already syncing
            with patch(
                "app.api.v1.portal.get_sync_state",
                new=AsyncMock(return_value=(True, None)),
            ):
                conflict_sync = await client.post("/api/v1/portal/sync")
                assert conflict_sync.status_code == 409
                assert conflict_sync.json()["detail"]["error_code"] == "SYNC_IN_PROGRESS"

            # 4. Disconnect deletes stored credential
            disc = await client.post("/api/v1/portal/disconnect")
            assert disc.status_code == 200
            assert disc.json()["state"] == "NOT_CONNECTED"
            assert cred_store_state["row"] is None


@pytest.mark.asyncio
async def test_attendance_dashboard_subject_isolation_and_exact_calculator() -> None:
    sid = uuid4()
    web_sess = AuthenticatedWebSession(
        session_id=uuid4(),
        user_id=uuid4(),
        student_id=sid,
        token_hash="th",
        csrf_token_hash="ch",
        display_name="Pilot",
        email_normalized="pilot@vnrvjiet.in",
    )
    snap = _make_snapshot(sid, att=35, cond=45)
    student_rec = SimpleNamespace(id=sid, attendance_target=75.0)
    fake_db = MagicMock()

    class _FakeStudentRepo:
        def __init__(self, db: Any) -> None:
            pass

        async def get_by_id(self, s_id: Any) -> Any:
            return student_rec

    class _FakeCredRepo:
        def __init__(self, db: Any) -> None:
            pass

        async def get_by_student_and_portal(self, s_id: Any, portal: str) -> Any:
            return None

    app = _make_app(web_sess, fake_db)
    with (
        patch("app.api.v1.attendance.StudentRepository", _FakeStudentRepo),
        patch("app.api.v1.attendance.PortalCredentialRepository", _FakeCredRepo),
        patch(
            "app.api.v1.attendance.SubjectAliasRepository.list_for_student",
            new=AsyncMock(return_value={}),
        ),
        patch("app.api.v1.attendance.get_sync_state", new=AsyncMock(return_value=(False, None))),
        patch(
            "app.intelligence.services.attendance_service.AttendanceService.get_latest_snapshot",
            new=AsyncMock(return_value=snap),
        ) as mock_get_latest,
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="https://beru.example.invalid"
        ) as client:
            # Dashboard uses auto_sync=False and surfaces below-target subject first
            dash = await client.get("/api/v1/attendance/dashboard")
            assert dash.status_code == 200
            body = dash.json()
            assert body["available"] is True
            assert body["overall"]["attended"] == 35
            assert body["overall"]["conducted"] == 45
            assert body["overall"]["percentage"] == 77.78
            assert body["overall"]["safe_bunks"] == 1
            assert body["subjects"][0]["subject_code"] == "MATH101"
            assert body["subjects"][0]["status"] == "below"
            assert body["subjects"][0]["safe_bunks"] == 0
            assert mock_get_latest.call_args.kwargs.get("auto_sync") is False

            # Subject detail
            subj = await client.get("/api/v1/attendance/subjects/math101")
            assert subj.status_code == 200
            assert subj.json()["classes_needed"] == 4

            # Calculator edge cases (custom counts, zero DB writes)
            # 1) 74.996% rounds to 75.00% -> MUST still be below target
            bunk_edge = await client.post(
                "/api/v1/attendance/calculate",
                json={"mode": "bunk", "attended": 18749, "conducted": 25000, "target_percentage": 75.0},
            )
            assert bunk_edge.status_code == 200
            assert bunk_edge.json()["status"] == "below"
            assert bunk_edge.json()["safe_bunks"] == 0

            # 2) Recovery 35/45 -> 80% needs 5
            rec = await client.post(
                "/api/v1/attendance/calculate",
                json={"mode": "recovery", "attended": 35, "conducted": 45, "target_percentage": 80.0},
            )
            assert rec.status_code == 200
            assert rec.json()["classes_needed"] == 5

            # 3) 100% target unachievable after a miss
            rec_100 = await client.post(
                "/api/v1/attendance/calculate",
                json={"mode": "recovery", "attended": 9, "conducted": 10, "target_percentage": 100.0},
            )
            assert rec_100.status_code == 200
            assert rec_100.json()["achievable"] is False
            assert rec_100.json()["classes_needed"] is None

            # 4) What-if 35/45 miss 3
            wi = await client.post(
                "/api/v1/attendance/calculate",
                json={"mode": "what_if", "attended": 35, "conducted": 45, "future_miss": 3},
            )
            assert wi.status_code == 200
            assert wi.json()["projected_attended"] == 35
            assert wi.json()["projected_conducted"] == 48
            assert wi.json()["status"] == "below"

            # 5) Invalid attended > conducted rejected 400
            bad = await client.post(
                "/api/v1/attendance/calculate",
                json={"mode": "bunk", "attended": 50, "conducted": 40},
            )
            assert bad.status_code == 400
