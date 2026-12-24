"""Backend-controlled Google OpenID Connect (OIDC) authentication client.

Implements Authorization Code flow with:
- CSPRNG `state`, `nonce`, and PKCE (`S256`) sealed in an encrypted HttpOnly cookie.
- Minimal scopes only: `openid email profile` (no Gmail, Drive, or offline access).
- Server-side ID token verification via PyJWT (RS256) against cached Google JWKS.
- Strict verification of signature, `iss`, `aud`, `exp`, `iat`, `nonce`,
  `email_verified is True`, institutional `hd`, and non-empty `sub`.
- Zero storage or logging of `code`, `state`, `nonce`, `code_verifier`, `id_token`,
  `access_token`, or `client_secret`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from jwt.algorithms import RSAAlgorithm

GOOGLE_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"  # noqa: S105
GOOGLE_JWKS_URI = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_VALID_ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})
GOOGLE_SCOPES = "openid email profile"
OIDC_TX_TTL_SECONDS = 600
JWKS_CACHE_TTL_SECONDS = 3600
JWKS_MIN_REFRESH_INTERVAL_SECONDS = 60


class GoogleOIDCError(Exception):
    """Typed OIDC error carrying only a safe static `reason_code`."""

    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


@dataclass(frozen=True, slots=True)
class VerifiedGoogleIdentity:
    """Validated claims extracted from a Google ID token."""

    sub: str
    email_normalized: str
    hd: str
    display_name: str | None


@dataclass(frozen=True, slots=True)
class OIDCTxState:
    """Ephemeral Authorization Code transaction state sealed in cookie."""

    state: str
    nonce: str
    code_verifier: str
    expires_at: int


def _derive_fernet_key(secret_key: str, info: bytes) -> Fernet:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"beru-v1-key-derivation",
        info=info,
    )
    raw_key = hkdf.derive(secret_key.encode("utf-8"))
    return Fernet(base64.urlsafe_b64encode(raw_key))


def seal_oidc_tx(tx: OIDCTxState, secret_key: str) -> str:
    """Encrypt OIDC transaction state for storage in a short-lived HttpOnly cookie."""
    fernet = _derive_fernet_key(secret_key, b"beru-oidc-tx-v1")
    payload = json.dumps({
        "state": tx.state,
        "nonce": tx.nonce,
        "code_verifier": tx.code_verifier,
        "expires_at": tx.expires_at,
    }).encode("utf-8")
    return fernet.encrypt(payload).decode("ascii")


def unseal_oidc_tx(cookie_value: str, secret_key: str) -> OIDCTxState:
    """Decrypt and validate TTL on the sealed OIDC transaction cookie."""
    if not cookie_value:
        raise GoogleOIDCError("oidc_state_missing")
    fernet = _derive_fernet_key(secret_key, b"beru-oidc-tx-v1")
    try:
        raw = fernet.decrypt(cookie_value.encode("ascii"), ttl=OIDC_TX_TTL_SECONDS)
        data = json.loads(raw.decode("utf-8"))
    except (InvalidToken, ValueError, UnicodeDecodeError) as exc:
        raise GoogleOIDCError("oidc_state_invalid") from exc

    if not isinstance(data, dict):
        raise GoogleOIDCError("oidc_state_invalid")
    expires_at = data.get("expires_at")
    if not isinstance(expires_at, int) or int(time.time()) > expires_at:
        raise GoogleOIDCError("oidc_state_expired")

    state = data.get("state")
    nonce = data.get("nonce")
    verifier = data.get("code_verifier")
    if not all(isinstance(v, str) and v for v in (state, nonce, verifier)):
        raise GoogleOIDCError("oidc_state_invalid")
    return OIDCTxState(
        state=str(state),
        nonce=str(nonce),
        code_verifier=str(verifier),
        expires_at=expires_at,
    )


def _pkce_s256_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class GoogleJWKSProvider:
    """Simple cached Google JWKS fetcher with rate-limited unknown-`kid` refresh."""

    def __init__(
        self,
        jwks_uri: str = GOOGLE_JWKS_URI,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._jwks_uri = jwks_uri
        self._http_client = http_client
        self._keys: dict[str, Any] = {}
        self._expires_at: float = 0.0
        self._last_fetch: float = 0.0

    async def get_public_key(self, kid: str) -> Any:
        now = time.monotonic()
        needs_refresh = now >= self._expires_at or (
            kid not in self._keys
            and (now - self._last_fetch) >= JWKS_MIN_REFRESH_INTERVAL_SECONDS
        )
        if needs_refresh:
            await self._refresh(now)
        key = self._keys.get(kid)
        if key is None:
            raise GoogleOIDCError("oidc_jwks_kid_not_found")
        return key

    async def _refresh(self, now: float) -> None:
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=httpx.Timeout(10.0))
        try:
            resp = await client.get(self._jwks_uri)
            if resp.status_code != 200:
                raise GoogleOIDCError("oidc_jwks_fetch_failed")
            data = resp.json()
        except httpx.HTTPError as exc:
            raise GoogleOIDCError("oidc_jwks_fetch_failed") from exc
        except ValueError as exc:
            raise GoogleOIDCError("oidc_jwks_invalid") from exc
        finally:
            if owns_client:
                await client.aclose()

        raw_keys = data.get("keys") if isinstance(data, dict) else None
        if not isinstance(raw_keys, list) or not raw_keys:
            raise GoogleOIDCError("oidc_jwks_invalid")

        parsed: dict[str, Any] = {}
        for jwk in raw_keys:
            if isinstance(jwk, dict) and jwk.get("kty") == "RSA" and jwk.get("kid"):
                parsed[str(jwk["kid"])] = RSAAlgorithm.from_jwk(json.dumps(jwk))

        if not parsed:
            raise GoogleOIDCError("oidc_jwks_invalid")

        self._keys = parsed
        self._last_fetch = now
        self._expires_at = now + JWKS_CACHE_TTL_SECONDS


class GoogleOIDCClient:
    """Orchestrates Google OIDC login redirect, token exchange, and ID verification."""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        allowed_hd: str,
        secret_key: str,
        jwks_provider: GoogleJWKSProvider | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._allowed_hd = allowed_hd.strip().lower()
        self._secret_key = secret_key
        self._jwks = jwks_provider or GoogleJWKSProvider(http_client=http_client)
        self._http_client = http_client

    def is_configured(self) -> bool:
        return all([
            self._client_id,
            self._client_secret,
            self._redirect_uri,
            self._allowed_hd,
            self._secret_key,
        ])

    def build_authorization_request(self) -> tuple[str, str]:
        """Return `(authorization_url, sealed_tx_cookie)` for `/google/login`."""
        if not self.is_configured():
            raise GoogleOIDCError("oidc_not_configured")

        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(48)
        tx = OIDCTxState(
            state=state,
            nonce=nonce,
            code_verifier=code_verifier,
            expires_at=int(time.time()) + OIDC_TX_TTL_SECONDS,
        )
        sealed_cookie = seal_oidc_tx(tx, self._secret_key)

        params = {
            "client_id": self._client_id,
            "redirect_uri": self._redirect_uri,
            "response_type": "code",
            "scope": GOOGLE_SCOPES,
            "state": state,
            "nonce": nonce,
            "code_challenge": _pkce_s256_challenge(code_verifier),
            "code_challenge_method": "S256",
            "hd": self._allowed_hd,
            "prompt": "select_account",
        }
        return f"{GOOGLE_AUTH_ENDPOINT}?{urlencode(params)}", sealed_cookie

    async def exchange_and_verify(
        self,
        *,
        code: str,
        returned_state: str,
        sealed_tx_cookie: str,
    ) -> VerifiedGoogleIdentity:
        """Validate `state`, exchange `code` with PKCE, and verify Google ID token."""
        if not self.is_configured():
            raise GoogleOIDCError("oidc_not_configured")
        if not code or not returned_state:
            raise GoogleOIDCError("oidc_callback_missing_params")

        tx = unseal_oidc_tx(sealed_tx_cookie, self._secret_key)
        if not returned_state.isascii() or not hmac.compare_digest(returned_state, tx.state):
            raise GoogleOIDCError("oidc_state_mismatch")

        id_token = await self._exchange_code(code, tx.code_verifier)
        return await self.verify_id_token(id_token, expected_nonce=tx.nonce)

    async def _exchange_code(self, code: str, code_verifier: str) -> str:
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=httpx.Timeout(10.0))
        try:
            resp = await client.post(
                GOOGLE_TOKEN_ENDPOINT,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "redirect_uri": self._redirect_uri,
                    "code_verifier": code_verifier,
                },
            )
            if resp.status_code != 200:
                raise GoogleOIDCError("oidc_token_exchange_failed")
            data = resp.json()
        except httpx.HTTPError as exc:
            raise GoogleOIDCError("oidc_token_exchange_failed") from exc
        except ValueError as exc:
            raise GoogleOIDCError("oidc_token_exchange_invalid") from exc
        finally:
            if owns_client:
                await client.aclose()

        # Immediately discard access_token / refresh_token; keep only id_token in scope
        id_token = data.get("id_token") if isinstance(data, dict) else None
        if not isinstance(id_token, str) or not id_token:
            raise GoogleOIDCError("oidc_id_token_missing")
        return id_token

    async def verify_id_token(
        self,
        id_token: str,
        *,
        expected_nonce: str,
    ) -> VerifiedGoogleIdentity:
        """Strictly verify Google ID token signature and all required claims."""
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise GoogleOIDCError("oidc_id_token_malformed") from exc

        alg = header.get("alg")
        kid = header.get("kid")
        if alg != "RS256" or not isinstance(kid, str) or not kid:
            raise GoogleOIDCError("oidc_id_token_bad_header")

        public_key = await self._jwks.get_public_key(kid)
        try:
            claims = jwt.decode(
                id_token,
                key=public_key,
                algorithms=["RS256"],
                audience=self._client_id,
                leeway=30,
                options={
                    "require": ["exp", "iat", "iss", "aud", "sub"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_iat": True,
                    "verify_aud": True,
                },
            )
        except jwt.PyJWTError as exc:
            raise GoogleOIDCError("oidc_id_token_invalid") from exc

        if claims.get("iss") not in GOOGLE_VALID_ISSUERS:
            raise GoogleOIDCError("oidc_issuer_invalid")

        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not hmac.compare_digest(
            token_nonce, expected_nonce
        ):
            raise GoogleOIDCError("oidc_nonce_invalid")

        if claims.get("email_verified") is not True:
            raise GoogleOIDCError("oidc_email_unverified")

        hd = claims.get("hd")
        if not isinstance(hd, str) or hd.strip().lower() != self._allowed_hd:
            raise GoogleOIDCError("oidc_domain_rejected")

        sub = claims.get("sub")
        email = claims.get("email")
        if not isinstance(sub, str) or not sub.strip():
            raise GoogleOIDCError("oidc_sub_missing")
        if not isinstance(email, str) or not email.strip():
            raise GoogleOIDCError("oidc_email_missing")

        raw_name = claims.get("name")
        display_name = raw_name.strip()[:100] if isinstance(raw_name, str) and raw_name.strip() else None

        return VerifiedGoogleIdentity(
            sub=sub.strip(),
            email_normalized=email.strip().lower(),
            hd=hd.strip().lower(),
            display_name=display_name,
        )
