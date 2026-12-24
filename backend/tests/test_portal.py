"""
Public repository portal adapter contract tests.

Institution-specific login, session, and HTML parser tests are maintained
alongside the private portal adapter implementation in the private repository.
"""

import pytest

from app.integrations.portal.doctus import (
    DoctusAdapter,
    DoctusAdapterError,
    DoctusLoginError,
    DoctusSessionError,
)
from app.integrations.portal.parser import DoctusParser, DoctusParserError


class TestPublicPortalAdapterStub:
    """Verify the public stub preserves expected contracts cleanly."""

    @pytest.mark.asyncio
    async def test_login_raises_stub_error(self):
        async with DoctusAdapter() as adapter:
            with pytest.raises(DoctusAdapterError, match="omitted from the public repository"):
                await adapter.login("25071A0001", "placeholder-password")

    @pytest.mark.asyncio
    async def test_get_attendance_raises_stub_error(self):
        async with DoctusAdapter() as adapter:
            with pytest.raises(DoctusAdapterError, match="omitted from the public repository"):
                await adapter.get_attendance_and_semesters()

    def test_parser_raises_stub_error(self):
        with pytest.raises(DoctusParserError, match="omitted from the public repository"):
            DoctusParser.parse_semester_options("<html></html>")
        with pytest.raises(DoctusParserError, match="omitted from the public repository"):
            DoctusParser.parse_attendance("<html></html>")

    def test_error_hierarchy(self):
        assert issubclass(DoctusLoginError, DoctusAdapterError)
        assert issubclass(DoctusSessionError, DoctusAdapterError)
