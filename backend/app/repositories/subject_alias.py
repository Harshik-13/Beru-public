"""Repository for per-student confirmed subject code-to-name aliases."""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.subject_alias import SubjectAlias


class SubjectAliasRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_for_student(self, student_id: UUID) -> dict[str, str]:
        """Return `{UPPER_SUBJECT_CODE: display_name}` for a single student."""
        result = await self.session.execute(
            select(SubjectAlias.subject_code, SubjectAlias.display_name).where(
                SubjectAlias.student_id == student_id
            )
        )
        return {
            str(code).strip().upper(): str(name).strip()
            for code, name in result.all()
            if code and name
        }

    async def upsert(
        self,
        student_id: UUID,
        subject_code: str,
        display_name: str,
        *,
        source: str = "user_confirmed",
    ) -> SubjectAlias:
        """Atomically create or update a confirmed alias scoped strictly to `student_id`."""
        code_norm = subject_code.strip().upper()
        name_clean = display_name.strip()
        stmt = pg_insert(SubjectAlias).values(
            id=uuid4(),
            student_id=student_id,
            subject_code=code_norm,
            display_name=name_clean,
            source=source,
        )
        stmt = stmt.on_conflict_do_update(
            constraint="uq_subject_aliases_student_code",
            set_={
                "display_name": name_clean,
                "source": source,
                "updated_at": func.now(),
            },
        ).returning(SubjectAlias)
        result = await self.session.execute(stmt)
        return result.scalar_one()

    async def delete_for_student(self, student_id: UUID, subject_code: str) -> bool:
        """Delete a confirmed alias scoped strictly to `student_id`."""
        code_norm = subject_code.strip().upper()
        result = await self.session.execute(
            delete(SubjectAlias).where(
                SubjectAlias.student_id == student_id,
                SubjectAlias.subject_code == code_norm,
            )
        )
        return bool(result.rowcount)
