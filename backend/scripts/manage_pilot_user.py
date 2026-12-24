"""No-password administrative CLI for provisioning/managing the V1 Google OIDC pilot user.

Usage (from repo root with PYTHONPATH=backend):
  python backend/scripts/manage_pilot_user.py provision --email student@vnrvjiet.in --hd vnrvjiet.in --name "Name" --roll 25XXXXXX
  python backend/scripts/manage_pilot_user.py disable --email student@vnrvjiet.in
  python backend/scripts/manage_pilot_user.py unbind-google --email student@vnrvjiet.in
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import sys

from app.core.config import settings
from app.core.database import async_session_factory, engine
from app.models.student import Student
from app.repositories.app_session import AppSessionRepository
from app.repositories.app_user import AppUserRepository


def hash_verified_roll(roll_number: str, hmac_key: str) -> str:
    clean = roll_number.strip().upper()
    return hmac.new(
        hmac_key.encode("utf-8"),
        f"doctus:{clean}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


async def _provision(email: str, hd: str, name: str, roll: str) -> None:
    if not settings.portal_identity_hmac_key or len(settings.portal_identity_hmac_key) < 32:
        raise SystemExit("PORTAL_IDENTITY_HMAC_KEY (min 32 chars) must be configured.")

    email_norm = email.strip().lower()
    hd_norm = hd.strip().lower()
    if not email_norm.endswith(f"@{hd_norm}"):
        raise SystemExit("Email domain must match --hd institutional domain.")

    roll_hash = hash_verified_roll(roll, settings.portal_identity_hmac_key)

    async with async_session_factory() as db:
        user_repo = AppUserRepository(db)
        existing = await user_repo.get_by_email(email_norm)
        if existing is not None:
            raise SystemExit("An app_users row already exists for that email.")

        student = Student(name=name.strip(), verified_roll_hash=roll_hash)
        db.add(student)
        await db.flush()
        await user_repo.create_pending(
            student_id=student.id,
            email_normalized=email_norm,
            google_hd=hd_norm,
            display_name=name.strip(),
        )
        await db.commit()
        print(f"Provisioned pending Google OIDC pilot user (student_id={student.id}).")


async def _disable(email: str) -> None:
    async with async_session_factory() as db:
        user_repo = AppUserRepository(db)
        session_repo = AppSessionRepository(db)
        user = await user_repo.get_by_email(email)
        if user is None:
            raise SystemExit("User not found.")
        await user_repo.disable(user.id)
        await session_repo.revoke_all_for_user(user.id)
        await db.commit()
        print(f"Disabled user and revoked all sessions (student_id={user.student_id}).")


async def _unbind_google(email: str) -> None:
    async with async_session_factory() as db:
        user_repo = AppUserRepository(db)
        session_repo = AppSessionRepository(db)
        user = await user_repo.get_by_email(email)
        if user is None:
            raise SystemExit("User not found.")
        await user_repo.unbind_google_sub(user.id)
        await session_repo.revoke_all_for_user(user.id)
        await db.commit()
        print(f"Unbound Google sub and revoked all sessions (student_id={user.student_id}).")


async def _main() -> None:
    parser = argparse.ArgumentParser(description="Manage V1 Google OIDC pilot user")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_prov = sub.add_parser("provision")
    p_prov.add_argument("--email", required=True)
    p_prov.add_argument("--hd", required=True)
    p_prov.add_argument("--name", required=True)
    p_prov.add_argument("--roll", required=True)

    p_dis = sub.add_parser("disable")
    p_dis.add_argument("--email", required=True)

    p_unb = sub.add_parser("unbind-google")
    p_unb.add_argument("--email", required=True)

    args = parser.parse_args()
    try:
        if args.cmd == "provision":
            await _provision(args.email, args.hd, args.name, args.roll)
        elif args.cmd == "disable":
            await _disable(args.email)
        elif args.cmd == "unbind-google":
            await _unbind_google(args.email)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_main())
    sys.exit(0)
