"""Server-side opaque web session model (stores SHA-256 token hashes only)."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class AppSession(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Server-side session record for Beru web authentication."""

    __tablename__ = "app_sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )

    student_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("students.id", ondelete="CASCADE"),
        nullable=False,
    )

    # SHA-256 hex digest of the opaque 256-bit session cookie token.
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    # SHA-256 hex digest of the session-bound CSRF token (never stored raw).
    csrf_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_app_sessions_token_hash"),
        Index("ix_app_sessions_student_id_expires_at", "student_id", "expires_at"),
    )

    def __repr__(self) -> str:
        return (
            f"<AppSession(id={self.id}, student_id={self.student_id}, "
            f"revoked={self.revoked_at is not None})>"
        )
