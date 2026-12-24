"""Unit & API tests for subject code aliases, suggest-names, and shortform matching."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.v1.assistant import (
    _execute_readonly_tool,
    _MinimizedAttendance,
    _MinimizedSubject,
    _sanitize_outbound_subject_label,
    get_assistant_llm_provider,
)
from app.api.v1.assistant import router as assistant_router
from app.api.v1.attendance import router as attendance_router
from app.integrations.portal.subject_catalog import resolve_subject_display_name
from app.intelligence.providers.base import LLMResponse, LLMToolCall
from app.security.web_auth import (
    AuthenticatedWebSession,
    get_db,
    require_csrf,
    require_web_session,
)


def _sample_subjects() -> _MinimizedAttendance:
    return _MinimizedAttendance(
        target_percentage=75.0,
        overall_attended=80,
        overall_conducted=100,
        subjects=(
            _MinimizedSubject("25PC1CS201", "Operating Systems", 18, 20),
            _MinimizedSubject("25PC1CS202", "Database Management Systems", 14, 20),
            _MinimizedSubject("25PC1CS203", "Design and Analysis of Algorithms", 16, 20),
            _MinimizedSubject("25BS1MT101", "Discrete Mathematics", 15, 20),
            _MinimizedSubject("25PC1CS204", "25PC1CS204", 17, 20),
        ),
    )


def test_resolve_subject_display_name_precedence_and_none_guard() -> None:
    # Confirmed alias always wins over catalog and portal name
    name, src = resolve_subject_display_name(
        "25pc1cs201",
        portal_name="Portal OS",
        aliases={"25PC1CS201": "Operating Systems"},
        catalog={"25PC1CS201": "Catalog OS"},
    )
    assert (name, src) == ("Operating Systems", "confirmed")

    # Catalog wins when no alias
    name, src = resolve_subject_display_name(
        "25PC1CS201",
        portal_name=None,
        aliases={},
        catalog={"25PC1CS201": "Catalog OS"},
    )
    assert (name, src) == ("Catalog OS", "catalog")

    # Portal None / "None" / echoed code falls back cleanly to code (never literal "None")
    assert resolve_subject_display_name("25PC1CS204", portal_name=None) == ("25PC1CS204", "code")
    assert resolve_subject_display_name("25PC1CS204", portal_name="None") == ("25PC1CS204", "code")
    assert resolve_subject_display_name("25PC1CS204", portal_name="25PC1CS204") == ("25PC1CS204", "code")


def test_shortform_acronym_and_normalized_code_matching() -> None:
    data = _sample_subjects()

    # Exact acronyms
    os_res = _execute_readonly_tool("get_subject_attendance", {"subject": "OS"}, data)
    assert os_res["subject_code"] == "25PC1CS201"
    assert os_res["scope"] == "Operating Systems"

    dbms_res = _execute_readonly_tool("get_subject_attendance", {"subject": "dbms"}, data)
    assert dbms_res["subject_code"] == "25PC1CS202"

    daa_res = _execute_readonly_tool("get_subject_attendance", {"subject": "DAA"}, data)
    assert daa_res["subject_code"] == "25PC1CS203"

    # Shortword normalization ("maths" -> "mathematics")
    math_res = _execute_readonly_tool("get_subject_attendance", {"subject": "discrete maths"}, data)
    assert math_res["subject_code"] == "25BS1MT101"

    # Alphanumeric normalization (spaces/hyphens in code)
    spaced = _execute_readonly_tool("get_subject_attendance", {"subject": "25PC1 CS-201"}, data)
    assert spaced["subject_code"] == "25PC1CS201"

    # Guard against literal "None" false match
    none_res = _execute_readonly_tool("get_subject_attendance", {"subject": "none"}, data)
    assert none_res["error"] == "subject_not_found"
    assert len(none_res["available_subjects"]) == 5


def test_dbms_theory_and_lab_ambiguity_returns_both_with_metrics() -> None:
    data = _MinimizedAttendance(
        target_percentage=75.0,
        overall_attended=30,
        overall_conducted=40,
        subjects=(
            _MinimizedSubject("25PC1CS202", "Database Management Systems", 16, 20),
            _MinimizedSubject("25PC2CS202", "Database Management Systems Laboratory", 14, 20),
        ),
    )
    res = _execute_readonly_tool("get_subject_attendance", {"subject": "dbms"}, data)
    assert res["error"] == "ambiguous_subject"
    assert len(res["matches"]) == 2
    codes = {m["subject_code"] for m in res["matches"]}
    assert codes == {"25PC1CS202", "25PC2CS202"}
    assert all("percentage" in m and "safe_bunks" in m for m in res["matches"])

    # Compound "dbms lab" targets the laboratory course uniquely
    lab_res = _execute_readonly_tool("get_subject_attendance", {"subject": "dbms lab"}, data)
    assert lab_res["subject_code"] == "25PC2CS202"


def test_list_subjects_tool() -> None:
    data = _sample_subjects()
    res = _execute_readonly_tool("list_subjects", {}, data)
    assert res["count"] == 5
    assert res["subjects"][0] == {
        "subject_code": "25PC1CS201",
        "subject_name": "Operating Systems",
    }


def test_outbound_alias_redacts_email_and_non_ascii_exact_match() -> None:
    # CWE-359: emails and secret-like strings never leave backend in subject labels
    assert _sanitize_outbound_subject_label("student@vnrvjiet.in", "25PC1CS201") == "25PC1CS201"
    assert (
        _sanitize_outbound_subject_label("Operating Systems student@vnrvjiet.in", "25PC1CS201")
        == "Operating Systems"
    )
    assert _sanitize_outbound_subject_label("Bearer secret_tok_12345", "25PC1CS201") == "25PC1CS201"

    # Non-ASCII exact match works while punctuation-only query stays rejected
    data = _MinimizedAttendance(
        target_percentage=75.0,
        overall_attended=10,
        overall_conducted=12,
        subjects=(_MinimizedSubject("25BS1MT901", "गणित", 10, 12),),
    )
    found = _execute_readonly_tool("get_subject_attendance", {"subject": "गणित"}, data)
    assert found["subject_code"] == "25BS1MT901"

    punct = _execute_readonly_tool("get_subject_attendance", {"subject": "---"}, data)
    assert punct["error"] == "subject_not_found"


def _make_snapshot(student_id: Any) -> Any:
    subj_os = SimpleNamespace(
        subject_code="25PC1CS201",
        subject_name=None,
        cumulative_attended=18,
        cumulative_conducted=20,
        monthly_attended=None,
        monthly_conducted=None,
        monthly_period=None,
        monthly_percentage=lambda: None,
    )
    subj_dbms = SimpleNamespace(
        subject_code="25PC1CS202",
        subject_name=None,
        cumulative_attended=14,
        cumulative_conducted=20,
        monthly_attended=None,
        monthly_conducted=None,
        monthly_period=None,
        monthly_percentage=lambda: None,
    )
    return SimpleNamespace(
        id=uuid4(),
        student_id=student_id,
        overall_attended=32,
        overall_conducted=40,
        overall_percentage=lambda: 80.0,
        captured_at=datetime.now(UTC),
        semester_id="2026-1",
        subjects=[subj_os, subj_dbms],
    )


def _make_app(web_sess: AuthenticatedWebSession, fake_db: Any, provider: Any = None) -> FastAPI:
    app = FastAPI()
    app.include_router(attendance_router)
    app.include_router(assistant_router)
    app.dependency_overrides[get_db] = lambda: fake_db
    app.dependency_overrides[require_web_session] = lambda: web_sess
    app.dependency_overrides[require_csrf] = lambda: web_sess

    async def _yield_provider() -> Any:
        try:
            yield provider
        finally:
            if provider is not None:
                await provider.close()

    app.dependency_overrides[get_assistant_llm_provider] = _yield_provider
    return app


@pytest.mark.asyncio
async def test_suggest_names_sends_bare_codes_only_and_filters_extra_keys() -> None:
    student_id = uuid4()
    web_sess = AuthenticatedWebSession(
        user_id=uuid4(),
        student_id=student_id,
        session_id=uuid4(),
        token_hash="th",
        csrf_token_hash="ch",
        display_name="Dummy Student",
        email_normalized="dummy@vnrvjiet.in",
    )
    fake_db = MagicMock()
    fake_db.commit = AsyncMock()
    snapshot = _make_snapshot(student_id)

    mock_provider = MagicMock()
    mock_provider.close = AsyncMock()
    mock_provider.chat_completion = AsyncMock(
        return_value=LLMResponse(
            content=json.dumps(
                {
                    "25PC1CS201": "**Operating Systems**",
                    "25PC1CS202": "Database Management Systems",
                    "HALLUCINATED999": "Fake Course",
                }
            ),
            tool_calls=[],
        )
    )

    app = _make_app(web_sess, fake_db)
    with (
        patch("app.integrations.portal.subject_catalog._DEFAULT_CATALOG", {}),
        patch("app.api.v1.attendance.check_persistent_limit", new=AsyncMock()),
        patch(
            "app.api.v1.attendance.AttendanceService.get_latest_snapshot",
            new=AsyncMock(return_value=snapshot),
        ),
        patch(
            "app.api.v1.attendance.SubjectAliasRepository.list_for_student",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "app.api.v1.attendance.create_llm_provider",
            new=AsyncMock(return_value=mock_provider),
        ),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://beru.example.invalid",
        ) as client:
            resp = await client.post("/api/v1/attendance/subjects/suggest-names")

    assert resp.status_code == 200
    body = resp.json()
    assert body["llm_available"] is True
    assert {s["subject_code"] for s in body["suggestions"]} == {"25PC1CS201", "25PC1CS202"}
    assert all(s["source"] == "llm_unverified" for s in body["suggestions"])
    # Markdown asterisks stripped
    by_code = {s["subject_code"]: s["suggested_name"] for s in body["suggestions"]}
    assert by_code["25PC1CS201"] == "Operating Systems"

    # Privacy check: prompt contains bare codes only (zero email, student_id, or counts)
    sent_messages = mock_provider.chat_completion.call_args.kwargs["messages"]
    combined = " ".join(m.content for m in sent_messages)
    assert "25PC1CS201" in combined
    assert "25PC1CS202" in combined
    assert str(student_id) not in combined
    assert "dummy@vnrvjiet.in" not in combined
    assert "18" not in combined
    assert "14" not in combined


@pytest.mark.asyncio
async def test_save_subject_alias_scoped_to_student_and_used_in_assistant() -> None:
    student_id = uuid4()
    web_sess = AuthenticatedWebSession(
        user_id=uuid4(),
        student_id=student_id,
        session_id=uuid4(),
        token_hash="th",
        csrf_token_hash="ch",
        display_name="Dummy Student",
        email_normalized="dummy@vnrvjiet.in",
    )
    fake_db = MagicMock()
    fake_db.commit = AsyncMock()
    snapshot = _make_snapshot(student_id)

    saved_alias = SimpleNamespace(display_name="Database Management Systems")
    mock_upsert = AsyncMock(return_value=saved_alias)

    mock_provider = MagicMock()
    mock_provider.close = AsyncMock()
    mock_provider.chat_completion = AsyncMock(
        side_effect=[
            LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="call_1",
                        name="get_subject_attendance",
                        arguments={"subject": "DBMS"},
                    )
                ],
            ),
            LLMResponse(
                content="Your DBMS attendance is 70.0% (14/20).",
                tool_calls=[],
            ),
        ]
    )

    app = _make_app(web_sess, fake_db, provider=mock_provider)
    with (
        patch(
            "app.api.v1.attendance.AttendanceService.get_latest_snapshot",
            new=AsyncMock(return_value=snapshot),
        ),
        patch(
            "app.api.v1.attendance.StudentRepository.get_by_id",
            new=AsyncMock(return_value=SimpleNamespace(id=student_id, attendance_target=75.0)),
        ),
        patch(
            "app.api.v1.attendance.SubjectAliasRepository.upsert",
            new=mock_upsert,
        ),
        patch(
            "app.api.v1.attendance.SubjectAliasRepository.list_for_student",
            new=AsyncMock(return_value={"25PC1CS202": "Database Management Systems"}),
        ),
        patch("app.api.v1.assistant.check_persistent_limit", new=AsyncMock()),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://beru.example.invalid",
        ) as client:
            put_resp = await client.put(
                "/api/v1/attendance/subjects/25pc1cs202/alias",
                json={"display_name": "Database Management Systems"},
            )
            ask_resp = await client.post(
                "/api/v1/assistant/ask",
                json={"question": "What is my DBMS attendance?"},
            )

    assert put_resp.status_code == 200
    assert put_resp.json() == {
        "subject_code": "25PC1CS202",
        "subject_name": "Database Management Systems",
        "name_source": "confirmed",
    }
    mock_upsert.assert_awaited_once_with(
        student_id,
        "25PC1CS202",
        "Database Management Systems",
        source="user_confirmed",
    )

    assert ask_resp.status_code == 200
    ask_body = ask_resp.json()
    assert ask_body["results"][0]["output"]["subject_code"] == "25PC1CS202"
    assert ask_body["results"][0]["output"]["scope"] == "Database Management Systems"
    # Verify Turn 1 system message includes code -> name directory (and no "None")
    first_sys = mock_provider.chat_completion.call_args_list[0].kwargs["messages"][0].content
    assert "25PC1CS202: Database Management Systems" in first_sys
    assert "25PC1CS201" in first_sys
    assert ": None" not in first_sys
