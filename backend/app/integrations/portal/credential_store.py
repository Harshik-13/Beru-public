"""
Fernet-based portal credential store implementation.

Provides secure encrypted credential storage using Fernet symmetric encryption.
Credentials are scoped to student_id and portal.
"""

import base64
from datetime import UTC, datetime
import os
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.portal.credentials import (
    FernetCredentialConfig,
    PortalCredentialStore,
)
from app.models.portal_credential import PortalCredential


class CredentialDecryptionError(Exception):
    """Raised when stored portal credentials cannot be decrypted."""


class FernetCredentialStore(PortalCredentialStore):
    """
    Fernet-encrypted credential store using database persistence.

    Encrypts passwords at rest using Fernet symmetric encryption.
    Each student's credentials are isolated by student_id and portal.
    """

    def __init__(self, session: AsyncSession, config: FernetCredentialConfig):
        self.session = session
        self._fernet = Fernet(config.encryption_key.encode())

    @staticmethod
    def generate_key() -> str:
        """Generate a new Fernet encryption key (base64-encoded)."""
        return base64.urlsafe_b64encode(os.urandom(32)).decode()

    async def save_credential(
        self,
        student_id: UUID,
        portal: str,
        roll_number: str,
        password: str,
        status: str = "CONNECTED",
        connected_at: datetime | None = None,
        last_successful_auth_at: datetime | None = None,
        binding_trust_level: str = "legacy_unverified",
    ) -> None:
        """Store encrypted portal credentials for a student."""
        encrypted_password = self._fernet.encrypt(password.encode()).decode()
        now = datetime.now(UTC)

        stmt = pg_insert(PortalCredential).values(
            student_id=student_id,
            portal=portal,
            roll_number=roll_number,
            encrypted_password=encrypted_password,
            status=status,
            connected_at=connected_at or now,
            last_successful_auth_at=last_successful_auth_at or now,
            binding_trust_level=binding_trust_level,
        )
        stmt = stmt.on_conflict_do_update(
            constraint="uq_portal_credential_student_portal",
            set_={
                "roll_number": stmt.excluded.roll_number,
                "encrypted_password": stmt.excluded.encrypted_password,
                "status": stmt.excluded.status,
                "connected_at": stmt.excluded.connected_at,
                "last_successful_auth_at": stmt.excluded.last_successful_auth_at,
                "binding_trust_level": stmt.excluded.binding_trust_level,
                "updated_at": now,
            },
        )
        await self.session.execute(stmt)
        await self.session.flush()

    async def get_credential(
        self, student_id: UUID, portal: str
    ) -> tuple[str, str] | None:
        """Retrieve decrypted portal credentials for a student."""
        result = await self.session.execute(
            select(PortalCredential).where(
                (PortalCredential.student_id == student_id)
                & (PortalCredential.portal == portal)
            )
        )
        credential = result.scalar_one_or_none()

        if credential is None:
            return None

        try:
            password = self._fernet.decrypt(
                credential.encrypted_password.encode()
            ).decode()
        except InvalidToken as exc:
            raise CredentialDecryptionError(
                "Stored portal credential could not be decrypted"
            ) from exc

        return credential.roll_number, password

    async def delete_credential(self, student_id: UUID, portal: str) -> None:
        """Delete portal credentials for a student."""
        await self.session.execute(
            delete(PortalCredential).where(
                (PortalCredential.student_id == student_id)
                & (PortalCredential.portal == portal)
            )
        )
        await self.session.flush()


# Import base64 here to avoid circular import issues
