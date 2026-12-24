"""Tests for Milestone 4: minimal read-only attendance-only AI assistant API."""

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
    READ_ONLY_ATTENDANCE_TOOLS,
    _execute_readonly_tool,
    _MinimizedAttendance,
    _MinimizedSubject,
    get_assistant_llm_provider,
)
from app.api.v1.assistant import router as assistant_router
from app.api.v1.attendance import router as attendance_router
from app.intelligence.providers.base import LLMResponse, LLMToolCall
from app.security.web_auth import (
    AuthenticatedWebSession,
    get_db,
    require_csrf,
    require_web_session,
)

TEST_BASE_URL = "https://beru.example.invalid"
DUMMY_ROLL = "25DUMMY001"
DUMMY_EMAIL = "pilot@vnrvjiet.in"
DUMMY_SECRET_KEY_VALUE = "sk-dummy-secret-must-never-leak-12345"


def _make_snapshot(student_id: Any, att: int = 35, cond: int = 45) -> Any:
    math_subj = SimpleNamespace(
        subject_code="MATH101",
        subject_name="Mathematics",
        cumulative_attended=14,
        cumulative_conducted=20,
        monthly_attended=None,
        monthly_conducted=None,
        monthly_period=None,
        monthly_percentage=lambda: None,
    )
    os_subj = SimpleNamespace(
        subject_code="CS201",
        subject_name="Operating Systems",
        cumulative_attended=21,
        cumulative_conducted=25,
        monthly_attended=None,
        monthly_conducted=None,
        monthly_period=None,
        monthly_percentage=lambda: None,
    )
    return SimpleNamespace(
        id=uuid4(),
        student_id=student_id,
        overall_attended=att,
        overall_conducted=cond,
        overall_percentage=lambda: round((att / cond) * 100.0, 2) if cond else 0.0,
        captured_at=datetime.now(UTC),
        semester_id="2026-1",
        subjects=[math_subj, os_subj],
    )


def _make_app(
    web_sess: AuthenticatedWebSession,
    fake_db: Any,
    provider: Any,
) -> FastAPI:
    app = FastAPI()
    app.include_router(attendance_router)
    app.include_router(assistant_router)
    app.dependency_overrides[get_db] = lambda: fake_db
    app.dependency_overrides[require_web_session] = lambda: web_sess
    app.dependency_overrides[require_csrf] = lambda: web_sess
    app.dependency_overrides[get_assistant_llm_provider] = _yield_provider(provider)
    return app


def _yield_provider(provider: Any) -> Any:
    async def _dep() -> Any:
        try:
            yield provider
        finally:
            if provider is not None:
                await provider.close()

    return _dep


def test_readonly_tool_allowlist_and_disallowed_tool_rejection() -> None:
    tool_names = {t["function"]["name"] for t in READ_ONLY_ATTENDANCE_TOOLS}
    assert tool_names == {
        "list_subjects",
        "get_attendance_summary",
        "get_attendance_extremes",
        "get_overall_attendance",
        "get_subject_attendance",
        "list_subjects_below_target",
        "calculate_safe_bunks",
        "calculate_required_classes",
        "simulate_what_if",
    }
    forbidden = {
        "set_attendance_target",
        "sync_attendance",
        "start_portal_connection",
        "get_today_schedule",
        "confirm_timetable",
    }
    assert tool_names.isdisjoint(forbidden)

    data = _MinimizedAttendance(
        target_percentage=75.0,
        overall_attended=35,
        overall_conducted=45,
        subjects=(
            _MinimizedSubject("EDGE", "Edge Case", 18749, 25000),
            _MinimizedSubject("ABV", "Just Above", 76, 101),
        ),
    )
    assert _execute_readonly_tool("set_attendance_target", {"target": 50}, data) == {
        "error": "tool_not_allowed"
    }
    edge = _execute_readonly_tool("calculate_safe_bunks", {"subject": "EDGE"}, data)
    assert edge["status"] == "below"
    assert edge["safe_bunks"] == 0

    above = _execute_readonly_tool("get_subject_attendance", {"subject": "ABV"}, data)
    assert above["status"] == "above"

    what_if = _execute_readonly_tool(
        "simulate_what_if", {"future_miss": 3}, data
    )
    assert what_if["projected_attended"] == 35
    assert what_if["projected_conducted"] == 48
    assert what_if["status"] == "below"


@pytest.mark.asyncio
async def test_assistant_two_turn_tool_call_minimized_payload_and_tx_closed() -> None:
    sid = uuid4()
    uid = uuid4()
    web_sess = AuthenticatedWebSession(
        session_id=uuid4(),
        user_id=uid,
        student_id=sid,
        token_hash="secret-token-hash-value",
        csrf_token_hash="secret-csrf-hash-value",
        display_name="Pilot Student",
        email_normalized=DUMMY_EMAIL,
    )
    snap = _make_snapshot(sid)
    student_rec = SimpleNamespace(id=sid, attendance_target=75.0)
    events: list[str] = []
    captured_payloads: list[str] = []

    fake_db = MagicMock()

    async def _commit() -> None:
        events.append("commit")

    fake_db.commit = AsyncMock(side_effect=_commit)

    call_idx = {"n": 0}

    async def _chat_completion(
        messages: list[Any],
        tools: Any = None,
        tool_choice: Any = None,
        temperature: float = 0.1,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        events.append(f"llm_{call_idx['n']}")
        call_idx["n"] += 1
        serialized = json.dumps(
            [
                {
                    "role": m.role,
                    "content": m.content,
                    "tool_calls": m.tool_calls,
                }
                for m in messages
            ]
        )
        captured_payloads.append(serialized)
        if call_idx["n"] == 1:
            return LLMResponse(
                content=None,
                tool_calls=(
                    LLMToolCall(
                        id="tc1",
                        name="list_subjects_below_target",
                        arguments={},
                    ),
                    LLMToolCall(
                        id="tc2",
                        name="calculate_safe_bunks",
                        arguments={"subject": "Operating Systems"},
                    ),
                ),
            )
        return LLMResponse(
            content="Mathematics is below 75% (14/20, 70.0%). In Operating Systems you can miss 3 classes safely."
        )

    fake_provider = MagicMock()
    fake_provider.chat_completion = AsyncMock(side_effect=_chat_completion)
    fake_provider.close = AsyncMock()

    class _FakeStudentRepo:
        def __init__(self, db: Any) -> None:
            pass

        async def get_by_id(self, s_id: Any) -> Any:
            return student_rec

    app = _make_app(web_sess, fake_db, fake_provider)
    with (
        patch("app.api.v1.attendance.StudentRepository", _FakeStudentRepo),
        patch(
            "app.repositories.subject_alias.SubjectAliasRepository.list_for_student",
            new=AsyncMock(return_value={}),
        ),
        patch("app.api.v1.assistant.check_persistent_limit", new=AsyncMock(return_value=None)),
        patch(
            "app.intelligence.services.attendance_service.AttendanceService.get_latest_snapshot",
            new=AsyncMock(return_value=snap),
        ) as mock_get_latest,
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url=TEST_BASE_URL) as client:
            resp = await client.post(
                "/api/v1/assistant/ask",
                json={"question": "Which subjects are below 75% and how many OS classes can I bunk?"},
            )

    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is True
    assert body["tools_used"] == ["list_subjects_below_target", "calculate_safe_bunks"]
    assert body["results"][0]["output"]["count"] == 1
    assert body["results"][0]["output"]["subjects"][0]["subject_code"] == "MATH101"
    assert body["results"][1]["output"]["safe_bunks"] == 3
    # Single LLM call (tool selection only); deterministic backend renders the exact answer.
    assert events == ["commit", "llm_0"]
    assert "MATH101" in body["answer"]
    assert "70.00%" in body["answer"]
    assert "3 safe classes" in body["answer"]
    assert "**" not in body["answer"]
    assert mock_get_latest.call_args.kwargs.get("auto_sync") is False
    fake_provider.close.assert_awaited_once()

    # Verify strict data minimization across BOTH LLM turns
    for payload in captured_payloads:
        assert str(sid) not in payload
        assert str(uid) not in payload
        assert DUMMY_EMAIL not in payload
        assert DUMMY_ROLL not in payload
        assert "secret-token-hash-value" not in payload
        assert "secret-csrf-hash-value" not in payload


@pytest.mark.asyncio
async def test_assistant_no_snapshot_and_llm_failure_do_not_break_dashboard() -> None:
    sid = uuid4()
    web_sess = AuthenticatedWebSession(
        session_id=uuid4(),
        user_id=uuid4(),
        student_id=sid,
        token_hash="th",
        csrf_token_hash="ch",
        display_name="Pilot",
        email_normalized=DUMMY_EMAIL,
    )
    snap = _make_snapshot(sid)
    student_rec = SimpleNamespace(id=sid, attendance_target=75.0)
    fake_db = MagicMock()
    fake_db.commit = AsyncMock()

    failing_provider = MagicMock()
    failing_provider.chat_completion = AsyncMock(
        side_effect=RuntimeError(f"upstream error with {DUMMY_SECRET_KEY_VALUE}")
    )
    failing_provider.close = AsyncMock()

    class _FakeStudentRepo:
        def __init__(self, db: Any) -> None:
            pass

        async def get_by_id(self, s_id: Any) -> Any:
            return student_rec

    class _FakeCredRepo:
        def __init__(self, db: Any) -> None:
            pass

        async def get_by_student_and_portal(self, s_id: Any, portal: str) -> Any:
            return None

    # 1. No snapshot -> returns cleanly without invoking LLM, and STILL closes provider
    no_snap_provider = MagicMock()
    no_snap_provider.chat_completion = AsyncMock()
    no_snap_provider.close = AsyncMock()
    app_no_snap = _make_app(web_sess, fake_db, no_snap_provider)
    with (
        patch("app.api.v1.attendance.StudentRepository", _FakeStudentRepo),
        patch(
            "app.repositories.subject_alias.SubjectAliasRepository.list_for_student",
            new=AsyncMock(return_value={}),
        ),
        patch("app.api.v1.assistant.check_persistent_limit", new=AsyncMock(return_value=None)),
        patch(
            "app.intelligence.services.attendance_service.AttendanceService.get_latest_snapshot",
            new=AsyncMock(return_value=None),
        ),
    ):
        async with AsyncClient(transport=ASGITransport(app=app_no_snap), base_url=TEST_BASE_URL) as client:
            r_empty = await client.post("/api/v1/assistant/ask", json={"question": "Overall attendance?"})
    assert r_empty.status_code == 200
    assert r_empty.json()["tools_used"] == []
    no_snap_provider.chat_completion.assert_not_awaited()
    no_snap_provider.close.assert_awaited_once()

    # 2. Provider failure -> 503 static message (no secret leak), dashboard still 200
    app_fail = _make_app(web_sess, fake_db, failing_provider)
    with (
        patch("app.api.v1.attendance.StudentRepository", _FakeStudentRepo),
        patch("app.api.v1.attendance.PortalCredentialRepository", _FakeCredRepo),
        patch(
            "app.repositories.subject_alias.SubjectAliasRepository.list_for_student",
            new=AsyncMock(return_value={}),
        ),
        patch("app.api.v1.attendance.get_sync_state", new=AsyncMock(return_value=(False, None))),
        patch("app.api.v1.assistant.check_persistent_limit", new=AsyncMock(return_value=None)),
        patch(
            "app.intelligence.services.attendance_service.AttendanceService.get_latest_snapshot",
            new=AsyncMock(return_value=snap),
        ),
    ):
        async with AsyncClient(transport=ASGITransport(app=app_fail), base_url=TEST_BASE_URL) as client:
            r_fail = await client.post("/api/v1/assistant/ask", json={"question": "How am I doing?"})
            r_dash = await client.get("/api/v1/attendance/dashboard")
    assert r_fail.status_code == 503
    assert r_fail.json()["detail"]["error_code"] == "ASSISTANT_UNAVAILABLE"
    assert DUMMY_SECRET_KEY_VALUE not in r_fail.text
    assert r_dash.status_code == 200
    assert r_dash.json()["available"] is True
    failing_provider.close.assert_awaited_once()


def test_openai_compatible_convert_messages_preserves_dict_tool_calls() -> None:
    """Regression test for CodeRabbit major finding #15."""
    from app.intelligence.providers.base import LLMMessage
    from app.intelligence.providers.openai_compatible import OpenAICompatibleLLMProvider

    provider = OpenAICompatibleLLMProvider()
    tool_call_dict = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "get_overall_attendance", "arguments": "{}"},
    }
    converted = provider._convert_messages(
        [
            LLMMessage(role="assistant", content="", tool_calls=[tool_call_dict]),
            LLMMessage(role="tool", content='{"percentage": 77.78}', tool_call_id="call_1"),
        ]
    )
    assert converted[0]["tool_calls"] == [tool_call_dict]
    assert converted[1]["tool_call_id"] == "call_1"


@pytest.mark.asyncio
async def test_assistant_provider_init_failure_returns_503() -> None:
    """Regression test for CodeRabbit finding #2: startup failure returns 503 not 500."""
    from fastapi import HTTPException

    with patch(
        "app.api.v1.assistant.create_llm_provider",
        new=AsyncMock(side_effect=RuntimeError("boom")),
    ):
        gen = get_assistant_llm_provider()
        with pytest.raises(HTTPException) as exc_info:
            await gen.__anext__()
    assert exc_info.value.status_code == 503
    assert exc_info.value.detail["error_code"] == "ASSISTANT_UNAVAILABLE"
