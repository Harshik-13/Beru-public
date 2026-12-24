"""Repository for web application users keyed by Google OIDC `sub`."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.app_user import AppUser, AppUserStatus


class AppUserRepository:
    """Data access layer for `app_users`."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, user_id: UUID) -> AppUser | None:
        result = await self.session.execute(
            select(AppUser).where(AppUser.id == user_id)
        )
        return result.scalar_one_or_none()

    async def get_by_google_sub(self, google_sub: str) -> AppUser | None:
        result = await self.session.execute(
            select(AppUser).where(AppUser.google_sub == google_sub)
        )
        return result.scalar_one_or_none()

    async def get_by_email(self, email_normalized: str) -> AppUser | None:
        result = await self.session.execute(
            select(AppUser).where(
                AppUser.email_normalized == email_normalized.strip().lower()
            )
        )
        return result.scalar_one_or_none()

    async def create_pending(
        self,
        *,
        student_id: UUID,
        email_normalized: str,
        google_hd: str,
        display_name: str | None = None,
    ) -> AppUser:
        user = AppUser(
            student_id=student_id,
            google_sub=None,
            google_hd=google_hd.strip().lower(),
            email_normalized=email_normalized.strip().lower(),
            display_name=display_name,
            status=AppUserStatus.PENDING_GOOGLE_BIND.value,
        )
        self.session.add(user)
        await self.session.flush()
        await self.session.refresh(user)
        return user

    async def atomic_bind_google_sub(
        self,
        *,
        email_normalized: str,
        google_sub: str,
        google_hd: str,
        display_name: str | None,
    ) -> AppUser | None:
        """Atomically bind Google `sub` on first login ONLY if pending and unbound.

        Never overwrites an existing `google_sub` or auto-links by email alone.
        """
        now = datetime.now(UTC)
        stmt = (
            update(AppUser)
            .where(
                AppUser.email_normalized == email_normalized.strip().lower(),
                AppUser.google_hd == google_hd.strip().lower(),
                AppUser.status == AppUserStatus.PENDING_GOOGLE_BIND.value,
                AppUser.google_sub.is_(None),
            )
            .values(
                google_sub=google_sub,
                display_name=display_name,
                status=AppUserStatus.ACTIVE.value,
                bound_at=now,
                last_login_at=now,
                updated_at=now,
            )
            .returning(AppUser)
        )
        result = await self.session.execute(stmt)
        user = result.scalar_one_or_none()
        await self.session.flush()
        return user

    async def touch_login(
        self,
        user_id: UUID,
        *,
        email_normalized: str | None = None,
        display_name: str | None = None,
    ) -> None:
        values: dict[str, object] = {
            "last_login_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
        }
        if email_normalized is not None:
            normalized = email_normalized.strip().lower()
            existing = await self.session.execute(
                select(AppUser.id).where(
                    AppUser.email_normalized == normalized,
                    AppUser.id != user_id,
                )
            )
            # Never fail login or reassign Google `sub` if another row owns the new email.
            if existing.scalar_one_or_none() is None:
                values["email_normalized"] = normalized
        if display_name is not None:
            values["display_name"] = display_name
        await self.session.execute(
            update(AppUser).where(AppUser.id == user_id).values(**values)
        )
        await self.session.flush()

    async def disable(self, user_id: UUID) -> None:
        await self.session.execute(
            update(AppUser)
            .where(AppUser.id == user_id)
            .values(status=AppUserStatus.DISABLED.value, updated_at=datetime.now(UTC))
        )
        await self.session.flush()

    async def unbind_google_sub(self, user_id: UUID) -> None:
        await self.session.execute(
            update(AppUser)
            .where(AppUser.id == user_id)
            .values(
                google_sub=None,
                bound_at=None,
                status=AppUserStatus.PENDING_GOOGLE_BIND.value,
                updated_at=datetime.now(UTC),
            )
        )
        await self.session.flush()
