"""Web application user model keyed by Google OIDC subject (`sub`)."""

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.student import Student


class AppUserStatus(str, enum.Enum):  # noqa: UP042
    PENDING_GOOGLE_BIND = "pending_google_bind"
    ACTIVE = "active"
    DISABLED = "disabled"


class AppUser(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Web application user bound to a single Student and Google OIDC `sub`."""

    __tablename__ = "app_users"

    student_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("students.id", ondelete="CASCADE"),
        nullable=False,
    )

    # Permanent external identity key (NULL only while pending first-login bind).
    google_sub: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Verified institutional Google Workspace hosted domain (e.g. vnrvjiet.in).
    google_hd: Mapped[str] = mapped_column(String(255), nullable=False)

    # Display cache & initial single-account allowlist check ONLY (not identity key).
    email_normalized: Mapped[str] = mapped_column(String(255), nullable=False)

    display_name: Mapped[str | None] = mapped_column(String(100), nullable=True)

    status: Mapped[str] = mapped_column(
        String(24),
        default=AppUserStatus.PENDING_GOOGLE_BIND.value,
        nullable=False,
    )

    bound_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    student: Mapped["Student"] = relationship("Student", lazy="selectin")

    __table_args__ = (
        UniqueConstraint("student_id", name="uq_app_users_student_id"),
        UniqueConstraint("google_sub", name="uq_app_users_google_sub"),
        UniqueConstraint("email_normalized", name="uq_app_users_email_normalized"),
        CheckConstraint(
            "status != 'active' OR google_sub IS NOT NULL",
            name="ck_app_users_active_requires_google_sub",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<AppUser(id={self.id}, student_id={self.student_id}, "
            f"status={self.status})>"
        )
