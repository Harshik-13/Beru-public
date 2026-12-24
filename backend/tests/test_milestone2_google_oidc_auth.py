"""Milestone 2 deterministic tests for Google OIDC auth, sessions, CSRF, and logging.

Uses an in-test generated RSA keypair, mocked JWKS, and mocked token exchange.
Zero external network requests. Zero real credentials. Zero secrets printed.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from jwt.algorithms import RSAAlgorithm

from app.api.v1.auth import get_google_oidc_client, router as auth_router
from app.core.config import AppEnvironment, settings
from app.core.structured_logging import safe_access_log_middleware
from app.models.app_user import AppUserStatus
from app.security.google_oidc import (
    GOOGLE_JWKS_URI,
    GoogleJWKSProvider,
    GoogleOIDCClient,
    GoogleOIDCError,
    OIDCTxState,
    seal_oidc_tx,
    unseal_oidc_tx,
)
from app.security.web_auth import (
    derive_csrf_token,
    get_db,
    hash_token,
)

TEST_SECRET_KEY = "test-secret-key-at-least-32-chars-long-for-hkdf"  # noqa: S105
TEST_CLIENT_ID = "dummy-client-id.apps.googleusercontent.com"
TEST_CLIENT_SECRET = "dummy-client-secret-value"  # noqa: S105
TEST_REDIRECT_URI = "https://beru.example.invalid/api/v1/auth/google/callback"
TEST_PUBLIC_ORIGIN = "https://beru.example.invalid"
TEST_ALLOWED_HD = "vnrvjiet.in"
TEST_PILOT_EMAIL = "pilot@vnrvjiet.in"
TEST_SUB = "google-sub-1234567890"


@pytest.fixture(scope="module")
def rsa_keys() -> tuple[Any, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = "test-kid-1"
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS256"
    return private_key, {"keys": [jwk_dict]}


def _sign_id_token(
    private_key: Any,
    *,
    kid: str = "test-kid-1",
    iss: str = "https://accounts.google.com",
    aud: str = TEST_CLIENT_ID,
    sub: str = TEST_SUB,
    email: str = TEST_PILOT_EMAIL,
    email_verified: Any = True,
    hd: str | None = TEST_ALLOWED_HD,
    nonce: str = "dummy-nonce",
    name: str = "Pilot Student",
    exp_offset: int = 300,
    alg: str = "RS256",
) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": iss,
        "aud": aud,
        "sub": sub,
        "email": email,
        "email_verified": email_verified,
        "nonce": nonce,
        "name": name,
        "iat": now,
        "exp": now + exp_offset,
    }
    if hd is not None:
        claims["hd"] = hd
    if alg == "none":
        return jwt.encode(claims, key="", algorithm="none")
    if alg == "HS256":
        return jwt.encode(claims, key="wrong-symmetric-key", algorithm="HS256")
    return jwt.encode(claims, private_key, algorithm=alg, headers={"kid": kid})


def _make_oidc_client(
    jwks_payload: dict[str, Any],
    *,
    id_token_to_return: str,
) -> GoogleOIDCClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == GOOGLE_JWKS_URI:
            return httpx.Response(200, json=jwks_payload)
        return httpx.Response(
            200,
            json={
                "id_token": id_token_to_return,
                "access_token": "SYNTH_GOOGLE_ACCESS_TOKEN_MUST_NOT_PERSIST",
            },
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    jwks = GoogleJWKSProvider(http_client=http_client)
    return GoogleOIDCClient(
        client_id=TEST_CLIENT_ID,
        client_secret=TEST_CLIENT_SECRET,
        redirect_uri=TEST_REDIRECT_URI,
        allowed_hd=TEST_ALLOWED_HD,
        secret_key=TEST_SECRET_KEY,
        jwks_provider=jwks,
        http_client=http_client,
    )


def test_oidc_tx_cookie_roundtrip_and_tamper_rejection() -> None:
    tx = OIDCTxState(
        state="s1",
        nonce="n1",
        code_verifier="v1",
        expires_at=int(time.time()) + 300,
    )
    sealed = seal_oidc_tx(tx, TEST_SECRET_KEY)
    unsealed = unseal_oidc_tx(sealed, TEST_SECRET_KEY)
    assert unsealed == tx

    with pytest.raises(GoogleOIDCError) as exc_wrong_key:
        unseal_oidc_tx(sealed, "another-secret-key-at-least-32-chars!!")
    assert exc_wrong_key.value.reason_code == "oidc_state_invalid"

    expired = OIDCTxState(
        state="s1",
        nonce="n1",
        code_verifier="v1",
        expires_at=int(time.time()) - 5,
    )
    with pytest.raises(GoogleOIDCError) as exc_exp:
        unseal_oidc_tx(seal_oidc_tx(expired, TEST_SECRET_KEY), TEST_SECRET_KEY)
    assert exc_exp.value.reason_code == "oidc_state_expired"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("override", "expected_code"),
    [
        ({"alg": "none"}, "oidc_id_token_bad_header"),
        ({"alg": "HS256"}, "oidc_id_token_bad_header"),
        ({"iss": "https://evil.example.invalid"}, "oidc_issuer_invalid"),
        ({"aud": "wrong-audience"}, "oidc_id_token_invalid"),
        ({"exp_offset": -120}, "oidc_id_token_invalid"),
        ({"nonce": "wrong-nonce"}, "oidc_nonce_invalid"),
        ({"email_verified": False}, "oidc_email_unverified"),
        ({"hd": "gmail.com"}, "oidc_domain_rejected"),
        ({"hd": None}, "oidc_domain_rejected"),
        ({"sub": ""}, "oidc_sub_missing"),
    ],
)
async def test_id_token_rejects_invalid_claims(
    rsa_keys: tuple[Any, dict[str, Any]],
    override: dict[str, Any],
    expected_code: str,
) -> None:
    private_key, jwks_payload = rsa_keys
    tok = _sign_id_token(private_key, **override)
    client = _make_oidc_client(jwks_payload, id_token_to_return=tok)
    with pytest.raises(GoogleOIDCError) as exc:
        await client.verify_id_token(tok, expected_nonce="dummy-nonce")
    assert exc.value.reason_code == expected_code


@pytest.mark.asyncio
async def test_id_token_rejects_forged_signature(
    rsa_keys: tuple[Any, dict[str, Any]],
) -> None:
    _private_key, jwks_payload = rsa_keys
    attacker_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = _sign_id_token(attacker_key)
    client = _make_oidc_client(jwks_payload, id_token_to_return=forged)
    with pytest.raises(GoogleOIDCError) as exc:
        await client.verify_id_token(forged, expected_nonce="dummy-nonce")
    assert exc.value.reason_code == "oidc_id_token_invalid"


class _FakeDB:
    """Minimal in-memory store simulating AppUser/AppSession/Student/Audit repos."""

    def __init__(self, users: list[SimpleNamespace], students: dict[Any, SimpleNamespace]) -> None:
        self.users = users
        self.students = students
        self.sessions: list[SimpleNamespace] = []
        self.audits: list[Any] = []

    async def commit(self) -> None:
        return None


@pytest.mark.asyncio
async def test_full_oidc_login_bind_sub_resolution_csrf_logout_and_no_log_leak(
    rsa_keys: tuple[Any, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    private_key, jwks_payload = rsa_keys
    monkeypatch.setattr(settings, "app_env", AppEnvironment.PRODUCTION)
    monkeypatch.setattr(settings, "secret_key", TEST_SECRET_KEY)
    monkeypatch.setattr(settings, "app_public_origin", TEST_PUBLIC_ORIGIN)
    monkeypatch.setattr(settings, "google_client_id", TEST_CLIENT_ID)
    monkeypatch.setattr(settings, "google_client_secret", TEST_CLIENT_SECRET)
    monkeypatch.setattr(settings, "google_redirect_uri", TEST_REDIRECT_URI)
    monkeypatch.setattr(settings, "google_allowed_hd", TEST_ALLOWED_HD)
    monkeypatch.setattr(settings, "google_pilot_allowed_email", TEST_PILOT_EMAIL)

    student_id = uuid4()
    user_id = uuid4()
    pending_user = SimpleNamespace(
        id=user_id,
        student_id=student_id,
        google_sub=None,
        google_hd=TEST_ALLOWED_HD,
        email_normalized=TEST_PILOT_EMAIL,
        display_name="Pilot",
        status=AppUserStatus.PENDING_GOOGLE_BIND.value,
        bound_at=None,
        last_login_at=None,
    )
    fake_db = _FakeDB(
        users=[pending_user],
        students={student_id: SimpleNamespace(id=student_id, name="Pilot", attendance_target=75.0)},
    )

    class _FakeUserRepo:
        def __init__(self, db: Any) -> None:
            self.db = db

        async def get_by_id(self, uid: Any) -> Any:
            return next((u for u in self.db.users if u.id == uid), None)

        async def get_by_google_sub(self, sub: str) -> Any:
            return next((u for u in self.db.users if u.google_sub == sub), None)

        async def get_by_email(self, email: str) -> Any:
            return next((u for u in self.db.users if u.email_normalized == email.lower()), None)

        async def atomic_bind_google_sub(
            self, *, email_normalized: str, google_sub: str, google_hd: str, display_name: str | None
        ) -> Any:
            u = await self.get_by_email(email_normalized)
            if (
                u
                and u.google_hd == google_hd
                and u.status == AppUserStatus.PENDING_GOOGLE_BIND.value
                and u.google_sub is None
            ):
                u.google_sub = google_sub
                u.display_name = display_name
                u.status = AppUserStatus.ACTIVE.value
                return u
            return None

        async def touch_login(self, uid: Any, *, email_normalized: str | None = None, display_name: str | None = None) -> None:
            u = await self.get_by_id(uid)
            if u:
                if email_normalized:
                    u.email_normalized = email_normalized
                if display_name:
                    u.display_name = display_name

    class _FakeSessionRepo:
        def __init__(self, db: Any) -> None:
            self.db = db

        async def create(self, **kw: Any) -> Any:
            rec = SimpleNamespace(revoked_at=None, id=kw["session_id"], **{k: v for k, v in kw.items() if k != "session_id"})
            self.db.sessions.append(rec)
            return rec

        async def get_active_by_token_hash(self, token_hash: str) -> Any:
            now = datetime.now(UTC)
            return next(
                (s for s in self.db.sessions if s.token_hash == token_hash and s.revoked_at is None and s.expires_at > now),
                None,
            )

        async def revoke(self, session_id: Any) -> None:
            for s in self.db.sessions:
                if s.id == session_id:
                    s.revoked_at = datetime.now(UTC)

    class _FakeStudentRepo:
        def __init__(self, db: Any) -> None:
            self.db = db

        async def get_by_id(self, sid: Any) -> Any:
            return self.db.students.get(sid)

    class _FakeAudit:
        def __init__(self, db: Any) -> None:
            self.db = db

        async def log_google_login_success(self, **kw: Any) -> None:
            self.db.audits.append(("login_ok", kw))

        async def log_google_login_rejected(self, **kw: Any) -> None:
            self.db.audits.append(("login_rejected", kw))

        async def log_google_sub_binding_conflict(self, **kw: Any) -> None:
            self.db.audits.append(("sub_conflict", kw))

        async def log_web_logout(self, **kw: Any) -> None:
            self.db.audits.append(("logout", kw))

    token_holder = {"id_token": ""}

    def _oidc_factory() -> GoogleOIDCClient:
        return _make_oidc_client(jwks_payload, id_token_to_return=token_holder["id_token"])

    app = FastAPI()
    app.middleware("http")(safe_access_log_middleware)
    app.include_router(auth_router)
    app.dependency_overrides[get_db] = lambda: fake_db
    app.dependency_overrides[get_google_oidc_client] = _oidc_factory

    monkeypatch.setattr("app.api.v1.auth.AppUserRepository", _FakeUserRepo)
    monkeypatch.setattr("app.api.v1.auth.AppSessionRepository", _FakeSessionRepo)
    monkeypatch.setattr("app.api.v1.auth.StudentRepository", _FakeStudentRepo)
    monkeypatch.setattr("app.api.v1.auth.AuditService", _FakeAudit)
    monkeypatch.setattr("app.api.v1.auth.check_persistent_limit", AsyncMock(return_value=None))
    monkeypatch.setattr("app.security.web_auth.AppUserRepository", _FakeUserRepo)
    monkeypatch.setattr("app.security.web_auth.AppSessionRepository", _FakeSessionRepo)

    dummy_code = "SYNTH_AUTH_CODE_NEVER_LOG_99"
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url=TEST_PUBLIC_ORIGIN,
    ) as client:
        # 1. Start login -> sets OIDC tx cookie and requests minimal scopes only
        login_resp = await client.get("/api/v1/auth/google/login", follow_redirects=False)
        assert login_resp.status_code == 302
        auth_loc = urlparse(login_resp.headers["location"])
        q = parse_qs(auth_loc.query)
        assert q["scope"] == ["openid email profile"]
        assert q["code_challenge_method"] == ["S256"]
        assert q["hd"] == [TEST_ALLOWED_HD]
        state_val = q["state"][0]
        nonce_val = q["nonce"][0]

        # 2. First login binds Google `sub` and issues opaque session cookie
        token_holder["id_token"] = _sign_id_token(private_key, nonce=nonce_val)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            cb_resp = await client.get(
                f"/api/v1/auth/google/callback?code={dummy_code}&state={state_val}",
                follow_redirects=False,
            )
        assert cb_resp.status_code == 302
        assert cb_resp.headers["location"] == "/dashboard"
        assert pending_user.google_sub == TEST_SUB
        assert pending_user.status == AppUserStatus.ACTIVE.value
        # Guardrail 2: code & state MUST NEVER appear in logs!
        assert dummy_code not in caplog.text
        assert state_val not in caplog.text
        assert nonce_val not in caplog.text
        assert "SYNTH_GOOGLE_ACCESS_TOKEN_MUST_NOT_PERSIST" not in caplog.text
        # Session token stored only as SHA-256 hash
        raw_session_cookie = client.cookies.get("__Host-beru_session")
        assert raw_session_cookie
        assert fake_db.sessions[0].token_hash == hash_token(raw_session_cookie)
        assert fake_db.sessions[0].token_hash != raw_session_cookie

        # 3. GET /me returns derived CSRF token matching stored hash (no reversal!)
        me_resp = await client.get("/api/v1/auth/me")
        assert me_resp.status_code == 200
        me_data = me_resp.json()
        csrf_tok = me_data["csrf_token"]
        assert hash_token(csrf_tok) == fake_db.sessions[0].csrf_token_hash
        assert csrf_tok == derive_csrf_token(
            fake_db.sessions[0].id, fake_db.sessions[0].token_hash, TEST_SECRET_KEY
        )

        # 4. Logout rejects bad Origin and bad CSRF, succeeds when both match
        bad_origin = await client.post(
            "/api/v1/auth/logout",
            headers={"Origin": "https://evil.invalid", "X-CSRF-Token": csrf_tok},
        )
        assert bad_origin.status_code == 403

        bad_csrf = await client.post(
            "/api/v1/auth/logout",
            headers={"Origin": TEST_PUBLIC_ORIGIN, "X-CSRF-Token": "wrong"},
        )
        assert bad_csrf.status_code == 403

        ok_logout = await client.post(
            "/api/v1/auth/logout",
            headers={"Origin": TEST_PUBLIC_ORIGIN, "X-CSRF-Token": csrf_tok},
        )
        assert ok_logout.status_code == 200

        # 5. Revoked session cookie immediately rejected on /me
        client.cookies.set("__Host-beru_session", raw_session_cookie)
        after_logout = await client.get("/api/v1/auth/me")
        assert after_logout.status_code == 401

        # 6. Different `sub` claiming already-bound pilot email MUST be rejected (no auto-link!)
        login2 = await client.get("/api/v1/auth/google/login", follow_redirects=False)
        q2 = parse_qs(urlparse(login2.headers["location"]).query)
        token_holder["id_token"] = _sign_id_token(
            private_key, sub="attacker-different-sub", nonce=q2["nonce"][0]
        )
        conflict_resp = await client.get(
            f"/api/v1/auth/google/callback?code=SYNTH_CODE_2&state={q2['state'][0]}",
            follow_redirects=False,
        )
        assert conflict_resp.status_code == 302
        assert "account_conflict" in conflict_resp.headers["location"]
        assert pending_user.google_sub == TEST_SUB

        # 7. Same `sub` logs in even if Google email changed!
        login3 = await client.get("/api/v1/auth/google/login", follow_redirects=False)
        q3 = parse_qs(urlparse(login3.headers["location"]).query)
        token_holder["id_token"] = _sign_id_token(
            private_key,
            sub=TEST_SUB,
            email="renamed@vnrvjiet.in",
            nonce=q3["nonce"][0],
        )
        renamed_resp = await client.get(
            f"/api/v1/auth/google/callback?code=SYNTH_CODE_3&state={q3['state'][0]}",
            follow_redirects=False,
        )
        assert renamed_resp.status_code == 302
        assert renamed_resp.headers["location"] == "/dashboard"

        # 8. Unlisted account inside same institutional `hd` MUST be rejected
        login4 = await client.get("/api/v1/auth/google/login", follow_redirects=False)
        q4 = parse_qs(urlparse(login4.headers["location"]).query)
        token_holder["id_token"] = _sign_id_token(
            private_key,
            sub="other-student-sub",
            email="otherstudent@vnrvjiet.in",
            nonce=q4["nonce"][0],
        )
        other_resp = await client.get(
            f"/api/v1/auth/google/callback?code=SYNTH_CODE_4&state={q4['state'][0]}",
            follow_redirects=False,
        )
        assert other_resp.status_code == 302
        assert "not_authorized" in other_resp.headers["location"]
