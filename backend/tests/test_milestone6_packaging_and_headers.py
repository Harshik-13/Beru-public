"""Tests for Milestone 6: health/readiness, security headers, and SPA fallback."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.health import router as health_router
from app.core.config import AppEnvironment, settings
from app.main import _mount_spa, security_headers_middleware


@pytest.mark.asyncio
async def test_health_and_readiness_endpoints_hide_db_details() -> None:
    app = FastAPI()
    app.include_router(health_router)

    fake_session = AsyncMock()
    fake_session.execute = AsyncMock(return_value=MagicMock())
    fake_ctx = AsyncMock()
    fake_ctx.__aenter__ = AsyncMock(return_value=fake_session)
    fake_ctx.__aexit__ = AsyncMock(return_value=None)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://beru.example.invalid") as client:
        h = await client.get("/health")
        assert h.status_code == 200
        assert h.json() == {"status": "ok"}

        with patch("app.api.health.async_session_factory", return_value=fake_ctx):
            r_ok = await client.get("/ready")
        assert r_ok.status_code == 200
        assert r_ok.json() == {"status": "ready"}

        failing_ctx = AsyncMock()
        failing_ctx.__aenter__ = AsyncMock(side_effect=RuntimeError("postgresql://user:secret-pass@db/beru"))
        failing_ctx.__aexit__ = AsyncMock(return_value=None)
        with patch("app.api.health.async_session_factory", return_value=failing_ctx):
            r_fail = await client.get("/ready")
        assert r_fail.status_code == 503
        assert r_fail.json() == {"status": "not_ready"}
        assert "secret-pass" not in r_fail.text
        assert "postgresql://" not in r_fail.text


@pytest.mark.asyncio
async def test_security_headers_and_hsts_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_env", AppEnvironment.PRODUCTION)
    app = FastAPI()
    app.middleware("http")(security_headers_middleware)

    @app.get("/ping")
    async def _ping() -> dict[str, bool]:
        return {"ok": True}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://beru.example.invalid") as client:
        resp = await client.get("/ping")
    assert resp.status_code == 200
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
    assert "max-age=31536000" in resp.headers["strict-transport-security"]


@pytest.mark.asyncio
async def test_spa_fallback_serves_index_and_protects_api_and_traversal(
    tmp_path: Path,
) -> None:
    dist_dir = tmp_path / "dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>Beru SPA</body></html>", encoding="utf-8")
    (dist_dir / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("TOP_SECRET", encoding="utf-8")

    app = FastAPI()
    _mount_spa(app, dist_dir)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://beru.example.invalid") as client:
        spa = await client.get("/dashboard")
        assert spa.status_code == 200
        assert "Beru SPA" in spa.text
        assert spa.headers.get("cache-control") == "no-store"

        asset = await client.get("/assets/app.js")
        assert asset.status_code == 200
        assert "console.log" in asset.text

        api_miss = await client.get("/api/v1/does-not-exist")
        assert api_miss.status_code == 404

        traversal = await client.get("/..%2Fsecret.txt")
        assert "TOP_SECRET" not in traversal.text
