"""Regression tests for Phase 1 Cloud Run + Aiven hardening."""

from __future__ import annotations

import importlib
import sys
import tomllib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.core.database import (
    DB_MAX_OVERFLOW,
    DB_POOL_RECYCLE_SECONDS,
    DB_POOL_SIZE,
    DB_POOL_TIMEOUT_SECONDS,
    create_engine,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_database_pool_settings_match_aiven_free_budget() -> None:
    assert DB_POOL_SIZE == 2
    assert DB_MAX_OVERFLOW == 3
    assert DB_POOL_TIMEOUT_SECONDS == 15
    assert DB_POOL_RECYCLE_SECONDS == 1800

    with patch("app.core.database.create_async_engine") as mock_create:
        create_engine()
    kwargs = mock_create.call_args.kwargs
    assert kwargs["pool_size"] == 2
    assert kwargs["max_overflow"] == 3
    assert kwargs["pool_timeout"] == 15
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["pool_recycle"] == 1800


def test_entrypoint_does_not_run_migrations_on_startup() -> None:
    entrypoint = (REPO_ROOT / "backend" / "scripts" / "docker-entrypoint.sh").read_text(
        encoding="utf-8"
    )
    active_lines = [
        ln.strip()
        for ln in entrypoint.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    assert not any("alembic" in ln for ln in active_lines)
    assert any("--workers 1" in ln for ln in active_lines)
    assert any("--no-access-log" in ln for ln in active_lines)


def test_release_migration_script_requires_url_and_never_prints_it(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sys.path.insert(0, str(REPO_ROOT / "backend" / "scripts"))
    try:
        migrate = importlib.import_module("migrate")

        monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
        monkeypatch.delenv("DATABASE_URL", raising=False)
        assert migrate.main() == 1

        secret_url = "postgresql://migrator:SUPER_SECRET_PASSWORD@db.example.invalid/beru?sslmode=require"
        monkeypatch.setenv("MIGRATION_DATABASE_URL", secret_url)
        fake_res = MagicMock(returncode=0)
        with patch.object(migrate.subprocess, "run", return_value=fake_res) as mock_run:
            assert migrate.main() == 0
        mock_run.assert_called_once_with(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            check=False,
        )
        captured = capsys.readouterr()
        assert "SUPER_SECRET_PASSWORD" not in captured.out
        assert "SUPER_SECRET_PASSWORD" not in captured.err
        assert "MIGRATION_DATABASE_URL" in captured.out
    finally:
        sys.path.remove(str(REPO_ROOT / "backend" / "scripts"))


def test_ocr_dependencies_are_optional_and_not_required_for_v1_app() -> None:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    base_deps = " ".join(data["project"]["dependencies"]).lower()
    ocr_deps = " ".join(data["project"]["optional-dependencies"]["ocr"]).lower()

    for pkg in ("pdfplumber", "pypdfium2", "rapidocr_onnxruntime"):
        assert pkg not in base_deps
        assert pkg in ocr_deps

    # Verify V1 FastAPI app imports cleanly without OCR/PDF packages available
    blocked = {"pdfplumber": None, "pypdfium2": None, "rapidocr_onnxruntime": None}
    with patch.dict(sys.modules, blocked):
        reloaded = importlib.import_module("app.main")
        assert reloaded.app is not None
