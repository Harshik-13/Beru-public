"""
College portal adapter stub (public repository).

The live college-specific portal integration is intentionally omitted from this
public repository and maintained separately in the private deployment repo.

This module preserves the public adapter contract, exception hierarchy, and
session DTO so the application, API routes, and test harness remain cleanly
structured and importable.
"""

from dataclasses import dataclass

import httpx

from app.core.config import settings
from app.integrations.portal.dto import PortalAttendance, SemesterOption


class DoctusAdapterError(Exception):
    """Base exception for portal adapter errors."""


class DoctusLoginError(DoctusAdapterError):
    """Raised when portal authentication fails."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        is_credential_rejection: bool | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        if is_credential_rejection is not None:
            self.is_credential_rejection = is_credential_rejection
        elif status_code is not None and status_code >= 500:
            self.is_credential_rejection = False
        else:
            self.is_credential_rejection = True


class DoctusSessionError(DoctusAdapterError):
    """Raised when a portal session is invalid or expired."""


class DoctusParseError(DoctusAdapterError):
    """Raised when portal response parsing fails."""

    def __init__(self, message: str, original: Exception | None = None):
        super().__init__(message)
        self.original = original


@dataclass(frozen=True, slots=True)
class DoctusSession:
    """In-memory authenticated portal session contract."""

    cookies: httpx.Cookies
    protected_student_id: str


class DoctusAdapter:
    """
    Placeholder portal adapter for the public repository.

    Replace this module in your private deployment with an adapter that
    implements your institution's authorized integration mechanism.
    """

    BASE_URL = settings.portal_base_url.rstrip("/")

    def __init__(self) -> None:
        self._session: DoctusSession | None = None

    async def __aenter__(self) -> "DoctusAdapter":
        if not self.BASE_URL.lower().startswith("https://"):
            raise DoctusAdapterError("Portal base URL must use HTTPS")
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        self._session = None

    async def login(self, roll_number: str, password: str) -> DoctusSession:
        raise DoctusAdapterError(
            "Live portal adapter is omitted from the public repository. "
            "Configure a private portal adapter implementation for deployment."
        )

    async def get_attendance_and_semesters(
        self,
        target_semester_id: str | None = None,
    ) -> tuple[PortalAttendance, list[SemesterOption]]:
        raise DoctusAdapterError(
            "Live portal adapter is omitted from the public repository."
        )

    async def get_semesters(self) -> list[SemesterOption]:
        raise DoctusAdapterError(
            "Live portal adapter is omitted from the public repository."
        )

    async def get_attendance(self, semester_id: str) -> PortalAttendance:
        raise DoctusAdapterError(
            "Live portal adapter is omitted from the public repository."
        )
