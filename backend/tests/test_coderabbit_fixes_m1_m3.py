"""Regression tests for all 6 CodeRabbit review findings on Milestones 1-3."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.v1.attendance import _target_status
from app.api.v1.auth import get_google_oidc_client
from app.api.v1.auth import router as auth_router
from app.core.config import settings
from app.integrations.portal.doctus import DoctusAdapter, DoctusLoginError
from app.integrations.portal.sync_service import PortalSyncService
from app.intelligence.providers.fallback import FallbackLLMProvider
from app.security.google_oidc import GoogleOIDCClient, GoogleOIDCError, OIDCTxState, seal_oidc_tx
from app.security.web_auth import (
    AuthenticatedWebSession,
    get_oidc_cookie_name,
    require_csrf,
)

TEST_SECRET = "test-secret-key-for-coderabbit-fixes-minimum-32-bytes"
TEST_ORIGIN = "https://beru.example.invalid"


def test_target_status_compares_unrounded_ratio_not_safe_bunks() -> None:
    """Finding #4: 76/101 (~75.25%) at 75% target is 'above' even though safe_bunks == 0."""
    assert _target_status(76, 101, 75.0) == "above"
    assert _target_status(75, 100, 75.0) == "at_target"
    assert _target_status(74, 100, 75.0) == "below"
    assert _target_status(0, 0, 75.0) == "unavailable"


def test_fallback_provider_retries_remote_protocol_error_not_400() -> None:
    """Finding #3: RemoteProtocolError triggers failover; HTTP 400 remains excluded."""
    primary = MagicMock()
    secondary = MagicMock()
    provider = FallbackLLMProvider(primary=primary, fallback=secondary)

    assert provider._should_fallback(httpx.RemoteProtocolError("server disconnected")) is True

    req = httpx.Request("POST", "https://llm.example.invalid/v1/chat/completions")
    resp_400 = httpx.Response(400, request=req)
    assert (
        provider._should_fallback(httpx.HTTPStatusError("bad request", request=req, response=resp_400))
        is False
    )


@pytest.mark.skip(reason="Live DoctusAdapter implementation is omitted from the public repository")
@pytest.mark.asyncio
async def test_doctus_login_transport_errors_are_not_credential_rejections() -> None:
    """Finding #2: Verified against the private portal adapter in the private repository."""


@pytest.mark.asyncio
async def test_oidc_host_cookie_uses_root_path_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding #1: __Host- OIDC cookie must be set and deleted with Path=/."""
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "app_public_origin", TEST_ORIGIN)
    monkeypatch.setattr(settings, "secret_key", TEST_SECRET)
    cookie_name = get_oidc_cookie_name()
    assert cookie_name.startswith("__Host-")

    fake_oidc = MagicMock()
    fake_oidc.build_authorization_request.return_value = (
        "https://accounts.google.com/o/oauth2/v2/auth?state=dummy",
        "sealed-tx-cookie-value",
    )

    app = FastAPI()
    app.include_router(auth_router)
    app.dependency_overrides[get_google_oidc_client] = lambda: fake_oidc

    async with AsyncClient(transport=ASGITransport(app=app), base_url=TEST_ORIGIN) as client:
        login_resp = await client.get("/api/v1/auth/google/login", follow_redirects=False)
        assert login_resp.status_code == 302
        set_cookie_hdr = login_resp.headers.get("set-cookie", "")
        assert f"{cookie_name}=" in set_cookie_hdr
        assert "Path=/;" in set_cookie_hdr or set_cookie_hdr.endswith("Path=/")
        assert "Path=/api/v1/auth/google" not in set_cookie_hdr

        err_resp = await client.get(
            "/api/v1/auth/google/callback?error=access_denied", follow_redirects=False
        )
        assert err_resp.status_code == 302
        del_cookie_hdr = err_resp.headers.get("set-cookie", "")
        assert f"{cookie_name}=" in del_cookie_hdr
        assert "Path=/;" in del_cookie_hdr or del_cookie_hdr.endswith("Path=/")
        assert "Path=/api/v1/auth/google" not in del_cookie_hdr


@pytest.mark.asyncio
async def test_manual_sync_commits_read_tx_before_doctus_login() -> None:
    """Finding #5: _sync_attendance_unlocked commits the read transaction before adapter.login."""
    sid = uuid4()
    events: list[str] = []

    fake_session = MagicMock()

    async def _record_commit() -> None:
        events.append("commit")

    fake_session.commit = AsyncMock(side_effect=_record_commit)
    svc = PortalSyncService(fake_session)
    svc._credential_repo = MagicMock()
    svc._credential_repo.get_by_student_and_portal = AsyncMock(
        return_value=SimpleNamespace(portal="doctus", roll_number="25DUMMY001")
    )
    svc._credential_store = MagicMock()
    svc._credential_store.get_credential = AsyncMock(return_value=("25DUMMY001", "DUMMY_PASS"))

    mock_adapter = MagicMock()

    async def _record_login(roll: str, pw: str) -> None:
        events.append("login")

    mock_adapter.login = AsyncMock(side_effect=_record_login)
    svc.sync_attendance_with_session = AsyncMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(success=True)
    )

    with patch("app.integrations.portal.sync_service.DoctusAdapter") as mock_doctus_cls:
        mock_doctus_cls.return_value.__aenter__ = AsyncMock(return_value=mock_adapter)
        mock_doctus_cls.return_value.__aexit__ = AsyncMock(return_value=None)
        await svc._sync_attendance_unlocked(sid)

    assert events == ["commit", "login"]


@pytest.mark.asyncio
async def test_non_ascii_state_and_origin_rejected_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding #6: Non-ASCII state/origin must not raise TypeError in hmac.compare_digest."""
    monkeypatch.setattr(settings, "app_public_origin", TEST_ORIGIN)
    monkeypatch.setattr(settings, "secret_key", TEST_SECRET)
    monkeypatch.setattr(settings, "portal_credential_encryption_key", Fernet.generate_key().decode())

    client = GoogleOIDCClient(
        client_id="dummy-client-id",
        client_secret="dummy-client-secret",
        redirect_uri=f"{TEST_ORIGIN}/api/v1/auth/google/callback",
        allowed_hd="vnrvjiet.in",
        secret_key=TEST_SECRET,
    )
    sealed = seal_oidc_tx(
        OIDCTxState(
            state="ascii-state-123",
            nonce="ascii-nonce-456",
            code_verifier="ascii-verifier-789",
            expires_at=int(time.time()) + 300,
        ),
        TEST_SECRET,
    )

    with pytest.raises(GoogleOIDCError) as exc_info:
        await client.exchange_and_verify(
            code="dummy-code",
            returned_state="é",
            sealed_tx_cookie=sealed,
        )
    assert exc_info.value.reason_code == "oidc_state_mismatch"

    from fastapi import HTTPException

    web_sess = AuthenticatedWebSession(
        session_id=uuid4(),
        user_id=uuid4(),
        student_id=uuid4(),
        token_hash="th",
        csrf_token_hash="ch",
        display_name="Pilot",
        email_normalized="pilot@vnrvjiet.in",
    )
    fake_request = MagicMock()
    fake_request.headers = {"origin": "https://bäd.example.invalid", "x-csrf-token": "dummy"}
    with pytest.raises(HTTPException) as csrf_exc:
        require_csrf(fake_request, web_sess)
    assert csrf_exc.value.status_code == 403
    assert csrf_exc.value.detail == {"error_code": "INVALID_ORIGIN"}
