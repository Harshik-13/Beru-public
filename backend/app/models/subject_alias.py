"""Per-student confirmed subject code-to-name alias mappings."""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class SubjectAlias(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "subject_aliases"

    student_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("students.id", ondelete="CASCADE"),
        nullable=False,
    )
    subject_code: Mapped[str] = mapped_column(String(20), nullable=False)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    source: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="user_confirmed",
        server_default="user_confirmed",
    )

    __table_args__ = (
        UniqueConstraint(
            "student_id",
            "subject_code",
            name="uq_subject_aliases_student_code",
        ),
        Index("ix_subject_aliases_student_id", "student_id"),
    )

    def __repr__(self) -> str:
        return (
            f"<SubjectAlias(student_id={self.student_id}, "
            f"subject_code={self.subject_code}, source={self.source})>"
        )
