"""Regression tests for V1 Assistant accuracy upgrades (gaps #1–#8 vs Legacy Beru)."""

from __future__ import annotations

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
    _render_tool_results_plain,
    get_assistant_llm_provider,
)
from app.api.v1.assistant import router as assistant_router
from app.api.v1.attendance import router as attendance_router
from app.intelligence.providers.base import LLMResponse
from app.security.web_auth import (
    AuthenticatedWebSession,
    get_db,
    require_csrf,
    require_web_session,
)


def _sample_data() -> _MinimizedAttendance:
    return _MinimizedAttendance(
        target_percentage=75.0,
        overall_attended=80,
        overall_conducted=100,
        monthly_attended=16,
        monthly_conducted=20,
        monthly_period="December 2026",
        subjects=(
            _MinimizedSubject("S1", "Operating Systems", 9, 10, 4, 5, "December 2026"),
            _MinimizedSubject("S2", "Computer Networks", 18, 20, 6, 6, "December 2026"),
            _MinimizedSubject("S3", "Database Management Systems", 6, 10, 3, 5, "December 2026"),
            _MinimizedSubject("S4", "Design and Analysis of Algorithms", 12, 20, 3, 4, "December 2026"),
        ),
    )


def test_get_attendance_extremes_preserves_exact_ties() -> None:
    data = _sample_data()
    res = _execute_readonly_tool("get_attendance_extremes", {}, data)
    assert res["available"] is True
    assert {s["subject_code"] for s in res["highest"]} == {"S1", "S2"}
    assert {s["subject_code"] for s in res["lowest"]} == {"S3", "S4"}
    rendered = _render_tool_results_plain([{"tool": "get_attendance_extremes", "output": res}])
    assert "Highest attendance:" in rendered
    assert "Lowest attendance:" in rendered
    assert "Operating Systems" in rendered
    assert "Computer Networks" in rendered
    assert "Database Management Systems" in rendered
    assert "Design and Analysis of Algorithms" in rendered
    assert "**" not in rendered


def test_get_attendance_summary_includes_counts_and_monthly() -> None:
    data = _sample_data()
    res = _execute_readonly_tool("get_attendance_summary", {}, data)
    assert res["overall"]["attended"] == 80
    assert res["overall"]["conducted"] == 100
    assert res["overall"]["monthly_percentage"] == 80.0
    assert res["overall"]["monthly_period"] == "December 2026"
    assert len(res["subjects"]) == 4
    # Sorted lowest first
    assert res["subjects"][0]["percentage"] == 60.0

    rendered = _render_tool_results_plain([{"tool": "get_attendance_summary", "output": res}])
    assert "Overall attendance: 80.00% (80/100)" in rendered
    assert "Monthly (December 2026): 80.00% (16/20)." in rendered
    assert "Subject-wise:" in rendered


def test_simulate_what_if_includes_projected_safe_bunks_and_classes_needed() -> None:
    data = _sample_data()
    # 80/100 miss 5 -> 80/105 (76.19%) still above 75%, 1 safe bunk left (80/106 = 75.47%, 80/107 = 74.77%)
    still_ok = _execute_readonly_tool("simulate_what_if", {"future_miss": 5}, data)
    assert still_ok["projected_attended"] == 80
    assert still_ok["projected_conducted"] == 105
    assert still_ok["projected_safe_bunks"] == 1
    assert still_ok["projected_classes_needed"] == 0
    assert still_ok["delta_percentage"] == round(still_ok["projected_percentage"] - 80.0, 2)

    # 80/100 miss 10 -> 80/110 (72.73%) below 75%, need 10 consecutive classes (90/120 = 75.00%)
    drops = _execute_readonly_tool("simulate_what_if", {"future_miss": 10}, data)
    assert drops["status"] == "below"
    assert drops["projected_safe_bunks"] == 0
    assert drops["projected_classes_needed"] == 10
    text = _render_tool_results_plain([{"tool": "simulate_what_if", "output": drops}])
    assert "10 consecutive classes" in text


def _make_app(web_sess: AuthenticatedWebSession, fake_db: Any, provider: Any) -> FastAPI:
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
async def test_action_integrity_and_timetable_day_skip_guards_skip_llm() -> None:
    sid = uuid4()
    web_sess = AuthenticatedWebSession(
        user_id=uuid4(),
        student_id=sid,
        session_id=uuid4(),
        token_hash="th",
        csrf_token_hash="ch",
        display_name="Pilot",
        email_normalized="pilot@vnrvjiet.in",
    )
    fake_db = MagicMock()
    fake_db.commit = AsyncMock()

    mock_provider = MagicMock()
    mock_provider.chat_completion = AsyncMock()
    mock_provider.close = AsyncMock()

    app = _make_app(web_sess, fake_db, mock_provider)
    with patch("app.api.v1.assistant.check_persistent_limit", new=AsyncMock()):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://beru.example.invalid",
        ) as client:
            r_mut = await client.post(
                "/api/v1/assistant/ask",
                json={"question": "Set my attendance target to 85%"},
            )
            r_day = await client.post(
                "/api/v1/assistant/ask",
                json={"question": "What if I skip tomorrow?"},
            )

    assert r_mut.status_code == 200
    assert "read-only" in r_mut.json()["answer"].lower()
    assert r_day.status_code == 200
    assert "timetable" in r_day.json()["answer"].lower()
    mock_provider.chat_completion.assert_not_awaited()


@pytest.mark.asyncio
async def test_calculation_integrity_guard_blocks_ungrounded_llm_percentages() -> None:
    sid = uuid4()
    web_sess = AuthenticatedWebSession(
        user_id=uuid4(),
        student_id=sid,
        session_id=uuid4(),
        token_hash="th",
        csrf_token_hash="ch",
        display_name="Pilot",
        email_normalized="pilot@vnrvjiet.in",
    )
    fake_db = MagicMock()
    fake_db.commit = AsyncMock()
    snap = SimpleNamespace(
        id=uuid4(),
        student_id=sid,
        overall_attended=80,
        overall_conducted=100,
        captured_at=datetime.now(UTC),
        semester_id="2026-1",
        subjects=[
            SimpleNamespace(
                subject_code="CS201",
                subject_name="Operating Systems",
                cumulative_attended=80,
                cumulative_conducted=100,
                monthly_attended=None,
                monthly_conducted=None,
                monthly_period=None,
            )
        ],
    )

    hallucinating_provider = MagicMock()
    hallucinating_provider.chat_completion = AsyncMock(
        return_value=LLMResponse(
            content="Your projected attendance would be 82.5% after missing 2 classes.",
            tool_calls=[],
        )
    )
    hallucinating_provider.close = AsyncMock()

    app = _make_app(web_sess, fake_db, hallucinating_provider)
    with (
        patch("app.api.v1.assistant.check_persistent_limit", new=AsyncMock()),
        patch(
            "app.api.v1.attendance.StudentRepository.get_by_id",
            new=AsyncMock(return_value=SimpleNamespace(id=sid, attendance_target=75.0)),
        ),
        patch(
            "app.repositories.subject_alias.SubjectAliasRepository.list_for_student",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "app.intelligence.services.attendance_service.AttendanceService.get_latest_snapshot",
            new=AsyncMock(return_value=snap),
        ),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://beru.example.invalid",
        ) as client:
            resp = await client.post(
                "/api/v1/assistant/ask",
                json={"question": "Roughly where will I be if I take a break?"},
            )

    assert resp.status_code == 200
    ans = resp.json()["answer"]
    assert "82.5%" not in ans
    assert "exact" in ans.lower()


def test_coderabbit_edge_cases_words_unavailable_and_subject_monthly() -> None:
    from app.api.v1.assistant import _EXPLICIT_CLASS_COUNT_RE, _HYPOTHETICAL_SIM_RE

    # Written class counts recognized by day-skip guard
    assert _EXPLICIT_CLASS_COUNT_RE.search("What if I miss two classes tomorrow?")
    assert _EXPLICIT_CLASS_COUNT_RE.search("What if I miss a class tomorrow?")
    assert not _EXPLICIT_CLASS_COUNT_RE.search("What if I skip tomorrow?")

    # Hypothetical "If I ..." queries bypass mutation refusal
    assert _HYPOTHETICAL_SIM_RE.search(
        "If I miss 3 classes, how does my attendance change relative to my target?"
    )
    assert not _HYPOTHETICAL_SIM_RE.search("Set my attendance target to 85%")

    # 0/0 simulation renders unavailable message instead of "Still meets 75%"
    zero_out = {
        "scope": "New Subject",
        "current_percentage": 0.0,
        "projected_percentage": 0.0,
        "projected_attended": 0,
        "projected_conducted": 0,
        "delta_percentage": 0.0,
        "future_attend": 0,
        "future_miss": 0,
        "target_percentage": 75.0,
        "status": "unavailable",
    }
    zero_text = _render_tool_results_plain([{"tool": "simulate_what_if", "output": zero_out}])
    assert "no classes have been conducted" in zero_text.lower()
    assert "still meets" not in zero_text.lower()

    # Summary includes per-subject monthly metrics
    sum_res = _execute_readonly_tool("get_attendance_summary", {}, _sample_data())
    sum_text = _render_tool_results_plain([{"tool": "get_attendance_summary", "output": sum_res}])
    assert "Operating Systems (S1): 90.00% (9/10)" in sum_text
    assert "Monthly (December 2026): 80.00% (4/5)." in sum_text


@pytest.mark.asyncio
async def test_structured_dialogue_state_handles_skip_next_day_followup_zero_llm() -> None:
    sid = uuid4()
    web_sess = AuthenticatedWebSession(
        user_id=uuid4(),
        student_id=sid,
        session_id=uuid4(),
        token_hash="th",
        csrf_token_hash="ch",
        display_name="Pilot",
        email_normalized="pilot@vnrvjiet.in",
    )
    fake_db = MagicMock()
    fake_db.commit = AsyncMock()
    snap = SimpleNamespace(
        id=uuid4(),
        student_id=sid,
        overall_attended=80,
        overall_conducted=100,
        captured_at=datetime.now(UTC),
        semester_id="2026-1",
        subjects=[
            SimpleNamespace(
                subject_code="CS201",
                subject_name="Operating Systems",
                cumulative_attended=80,
                cumulative_conducted=100,
                monthly_attended=None,
                monthly_conducted=None,
                monthly_period=None,
            )
        ],
    )
    mock_provider = MagicMock()
    mock_provider.chat_completion = AsyncMock()
    mock_provider.close = AsyncMock()

    app = _make_app(web_sess, fake_db, mock_provider)
    with (
        patch("app.api.v1.assistant.check_persistent_limit", new=AsyncMock()),
        patch(
            "app.api.v1.attendance.StudentRepository.get_by_id",
            new=AsyncMock(return_value=SimpleNamespace(id=sid, attendance_target=75.0)),
        ),
        patch(
            "app.repositories.subject_alias.SubjectAliasRepository.list_for_student",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "app.intelligence.services.attendance_service.AttendanceService.get_latest_snapshot",
            new=AsyncMock(return_value=snap),
        ),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://beru.example.invalid",
        ) as client:
            r1 = await client.post(
                "/api/v1/assistant/ask",
                json={"question": "What if I skip next day?"},
            )
            assert r1.status_code == 200
            st1 = r1.json()["state"]
            assert st1["pending_action"] == "what_if"

            # Follow-up "6 classes" resolves immediately with ZERO LLM calls using structured slot state
            r2 = await client.post(
                "/api/v1/assistant/ask",
                json={"question": "6 classes", "state": st1},
            )
            assert r2.status_code == 200
            b2 = r2.json()
            assert b2["tools_used"] == ["simulate_what_if"]
            assert "80/106" in b2["answer"]
            assert "75.47%" in b2["answer"]
            assert b2["state"]["pending_action"] is None
            assert b2["state"]["last_future_miss"] == 6

    mock_provider.chat_completion.assert_not_awaited()
