"""add v1 mvp google oidc web auth tables

Revision ID: b5c6d7e8f9a0
Revises: a4b5c6d7e8f9
Create Date: 2026-12-20 13:15:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b5c6d7e8f9a0"
down_revision: str | None = "a4b5c6d7e8f9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "app_users",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("student_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("google_sub", sa.String(length=255), nullable=True),
        sa.Column("google_hd", sa.String(length=255), nullable=False),
        sa.Column("email_normalized", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=100), nullable=True),
        sa.Column(
            "status",
            sa.String(length=24),
            nullable=False,
            server_default="pending_google_bind",
        ),
        sa.Column("bound_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_app_users"),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["students.id"],
            name="fk_app_users_student_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("student_id", name="uq_app_users_student_id"),
        sa.UniqueConstraint("google_sub", name="uq_app_users_google_sub"),
        sa.UniqueConstraint("email_normalized", name="uq_app_users_email_normalized"),
        sa.CheckConstraint(
            "status != 'active' OR google_sub IS NOT NULL",
            name="ck_app_users_active_requires_google_sub",
        ),
    )

    op.create_table(
        "app_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("student_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("csrf_token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_app_sessions"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_users.id"],
            name="fk_app_sessions_user_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["students.id"],
            name="fk_app_sessions_student_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("token_hash", name="uq_app_sessions_token_hash"),
    )
    op.create_index(
        "ix_app_sessions_student_id_expires_at",
        "app_sessions",
        ["student_id", "expires_at"],
    )

    op.add_column(
        "students",
        sa.Column("verified_roll_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "portal_credentials",
        sa.Column(
            "binding_trust_level",
            sa.String(length=24),
            nullable=False,
            server_default="legacy_unverified",
        ),
    )
    op.create_foreign_key(
        "fk_portal_credentials_student_id",
        "portal_credentials",
        "students",
        ["student_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_portal_credentials_student_id",
        "portal_credentials",
        type_="foreignkey",
    )
    op.drop_column("portal_credentials", "binding_trust_level")
    op.drop_column("students", "verified_roll_hash")
    op.drop_index("ix_app_sessions_student_id_expires_at", table_name="app_sessions")
    op.drop_table("app_sessions")
    op.drop_table("app_users")
