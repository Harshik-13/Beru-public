"""Release-time database migration runner (intended for Cloud Run Jobs / CI releases).

Uses `MIGRATION_DATABASE_URL` (DDL-privileged role) when set, falling back to
`DATABASE_URL`. Exits non-zero on failure without printing connection strings or secrets.

Usage:
    python backend/scripts/migrate.py
"""

from __future__ import annotations

import os
import subprocess
import sys


def build_alembic_command() -> list[str]:
    return [sys.executable, "-m", "alembic", "upgrade", "head"]


def main() -> int:
    has_migration_url = bool(os.environ.get("MIGRATION_DATABASE_URL"))
    has_runtime_url = bool(os.environ.get("DATABASE_URL"))
    if not (has_migration_url or has_runtime_url):
        print(
            "ERROR: MIGRATION_DATABASE_URL or DATABASE_URL must be set.",
            file=sys.stderr,
        )
        return 1

    role_label = "MIGRATION_DATABASE_URL" if has_migration_url else "DATABASE_URL"
    print(f"Running release-time Alembic upgrade head using {role_label}...")
    result = subprocess.run(build_alembic_command(), check=False)  # noqa: S603
    if result.returncode != 0:
        print(f"ERROR: Alembic migration failed (exit={result.returncode}).", file=sys.stderr)
        return result.returncode
    print("Alembic migration completed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
