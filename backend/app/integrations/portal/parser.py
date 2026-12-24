"""
Portal response parser stub (public repository).

Institution-specific HTML parsing rules are intentionally omitted from this
public repository and maintained separately in the private deployment repo.
"""

from app.integrations.portal.dto import PortalAttendance, SemesterOption


class DoctusParserError(Exception):
    """Raised when portal response parsing fails."""


class DoctusParser:
    """Placeholder parser contract for the public repository."""

    @staticmethod
    def parse_semester_options(html: str) -> list[SemesterOption]:
        raise DoctusParserError(
            "Institution-specific portal parser is omitted from the public repository."
        )

    @staticmethod
    def parse_attendance(html: str, semester_id: str | None = None) -> PortalAttendance:
        raise DoctusParserError(
            "Institution-specific portal parser is omitted from the public repository."
        )
