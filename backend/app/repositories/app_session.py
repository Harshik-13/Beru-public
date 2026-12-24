"""Repository for server-side opaque web sessions (`app_sessions`)."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.app_session import AppSession


class AppSessionRepository:
    """Data access layer for `app_sessions`."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        student_id: UUID,
        token_hash: str,
        csrf_token_hash: str,
        expires_at: datetime,
    ) -> AppSession:
        record = AppSession(
            id=session_id,
            user_id=user_id,
            student_id=student_id,
            token_hash=token_hash,
            csrf_token_hash=csrf_token_hash,
            expires_at=expires_at,
        )
        self.session.add(record)
        await self.session.flush()
        return record

    async def get_active_by_token_hash(self, token_hash: str) -> AppSession | None:
        now = datetime.now(UTC)
        result = await self.session.execute(
            select(AppSession).where(
                AppSession.token_hash == token_hash,
                AppSession.revoked_at.is_(None),
                AppSession.expires_at > now,
            )
        )
        return result.scalar_one_or_none()

    async def revoke(self, session_id: UUID) -> None:
        now = datetime.now(UTC)
        await self.session.execute(
            update(AppSession)
            .where(AppSession.id == session_id, AppSession.revoked_at.is_(None))
            .values(revoked_at=now, updated_at=now)
        )
        await self.session.flush()

    async def revoke_all_for_user(self, user_id: UUID) -> None:
        now = datetime.now(UTC)
        await self.session.execute(
            update(AppSession)
            .where(AppSession.user_id == user_id, AppSession.revoked_at.is_(None))
            .values(revoked_at=now, updated_at=now)
        )
        await self.session.flush()
