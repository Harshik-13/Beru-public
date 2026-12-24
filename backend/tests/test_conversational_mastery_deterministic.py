"""Deterministic Unit and Regression Tests for Conversational Mastery (Track 1).

Covers:
1. Async safety in AttendanceService: timetable entries accessed strictly via entry_repo,
   never via un-awaited relationship .entries (which causes MissingGreenlet).
2. Timetable instructional-day derivation with lab batch filtering (Batch 1 vs Batch 2)
   and break exclusion.
3. Context safety: last_target_percentage is persisted on valid recovery/target operations,
   and expired/cleared when switching domain or unrelated intents.
4. AttendanceRenderer recovery rendering with approximate timeline labeling.
"""

from __future__ import annotations

import math
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.intelligence.models.context import ConversationContext, StudentContext
from app.intelligence.rendering.attendance_renderer import AttendanceRenderer
from app.intelligence.services.attendance_service import AttendanceService
from app.models.timetable import ActivityType, LabBatch


@pytest.mark.asyncio
async def test_async_entry_repo_strict_access_no_greenlet_violation():
    """Verify calculate_classes_needed uses awaited entry_repo without touching .entries."""
    mock_session = AsyncMock()
    service = AttendanceService(session=mock_session)

    # Mock snapshot
    mock_snapshot = MagicMock()
    mock_snapshot.overall_attended = 60
    mock_snapshot.overall_conducted = 100
    mock_snapshot.subjects = []
    service.get_latest_snapshot = AsyncMock(return_value=mock_snapshot)
    service._get_student_batch = AsyncMock(return_value="Batch 1")

    # Mock Timetable object
    timetable_id = uuid4()
    mock_timetable = MagicMock()
    mock_timetable.id = timetable_id

    # If mock_timetable.entries is accessed, raise MissingGreenlet simulator
    class ForbiddenProperty:
        def __get__(self, instance, owner):
            raise RuntimeError("MissingGreenlet: greenlet_spawn error - direct .entries access forbidden!")

    type(mock_timetable).entries = ForbiddenProperty()

    # Mock timetable entries via entry_repo
    entry1 = MagicMock(
        activity_name="Physics",
        activity_type=ActivityType.ACADEMIC,
        day_of_week=0,
        lab_batch=None,
    )
    entry2 = MagicMock(
        activity_name="Chemistry Lab",
        activity_type=ActivityType.LAB,
        day_of_week=0,
        lab_batch=LabBatch.BATCH_1,
    )
    entry3 = MagicMock(
        activity_name="Chemistry Lab B2",
        activity_type=ActivityType.LAB,
        day_of_week=0,
        lab_batch=LabBatch.BATCH_2,
    )
    entry_break = MagicMock(
        activity_name="Lunch Break",
        activity_type=ActivityType.BREAK,
        day_of_week=0,
        lab_batch=None,
    )
    entry4 = MagicMock(
        activity_name="Math",
        activity_type=ActivityType.ACADEMIC,
        day_of_week=1,
        lab_batch=None,
    )

    mock_entry_repo = MagicMock()
    mock_entry_repo.get_for_timetable = AsyncMock(
        return_value=[entry1, entry2, entry3, entry_break, entry4]
    )

    mock_timetable_service = MagicMock()
    mock_timetable_service.get_confirmed_timetable = AsyncMock(return_value=mock_timetable)
    mock_timetable_service.entry_repo = mock_entry_repo

    student_id = str(uuid4())
    # 60/100, target 75% -> (60 + x)/(100 + x) >= 0.75 -> 60 + x >= 75 + 0.75x -> 0.25x >= 15 -> x = 60
    result = await service.calculate_classes_needed(
        student_id=student_id,
        target_percentage=75.0,
        timetable_service=mock_timetable_service,
    )

    assert result.classes_needed == 60
    # Batch 1 student includes: entry1 (day 0), entry2 (day 0, B1), entry4 (day 1) -> 3 classes across 2 days
    # entry3 (B2) and entry_break are excluded!
    assert result.instructional_day_count == 2
    assert result.average_classes_per_day == 1.5  # 3 classes / 2 days
    assert result.estimated_working_days == math.ceil(60 / 1.5)  # 40 days
    # Verify repo was called and forbidden property was NEVER accessed
    mock_entry_repo.get_for_timetable.assert_awaited_once_with(timetable_id)


def test_conversation_context_target_persistence_and_expiration():
    """Verify last_target_percentage persists on attendance recovery/target and expires on domain switch."""
    std_id = uuid4()
    ctx = ConversationContext(student_id=std_id)
    assert ctx.last_target_percentage is None

    # Step 1: User asks for attendance recovery -> target 85%
    ctx = ctx.update_dialogue_state(
        intent="calculate_classes_needed",
        domain="attendance",
        target_percentage=85.0,
    )
    assert ctx.last_target_percentage == 85.0
    assert ctx.last_domain == "attendance"
    assert ctx.active_intent == "calculate_classes_needed"

    # Step 2: User asks a follow-up related to target (retains target)
    ctx = ctx.update_dialogue_state(
        intent="calculate_classes_needed",
        domain="attendance",
    )
    assert ctx.last_target_percentage == 85.0

    # Step 3: User switches domain to timetable -> target must expire to None
    ctx = ctx.update_dialogue_state(
        intent="get_today_schedule",
        domain="timetable",
    )
    assert ctx.last_target_percentage is None
    assert ctx.last_domain == "timetable"
    assert ctx.active_intent == "get_today_schedule"

    # Step 4: User sets attendance target explicitly -> target persists
    ctx = ctx.update_dialogue_state(
        intent="set_attendance_target",
        domain="attendance",
        target_percentage=80.0,
    )
    assert ctx.last_target_percentage == 80.0

    # Step 5: User switches to unrelated attendance intent (e.g. view_schedule or general banter)
    ctx = ctx.update_dialogue_state(
        intent="general_banter",
        domain="general",
    )
    assert ctx.last_target_percentage is None


def test_attendance_renderer_recovery_approximate_labeling():
    """Verify AttendanceRenderer renders recovery with '~X instructional days (approx.)'."""
    from app.intelligence.models.context import StudentProfile

    renderer = AttendanceRenderer()
    std_id = uuid4()
    dummy_student = StudentContext(
        student_id=std_id,
        profile=StudentProfile(student_id=std_id, name="Harsh"),
    )

    result_data = {
        "classes_needed": 12,
        "current_percentage": 68.5,
        "current_attended": 55,
        "current_conducted": 80,
        "projected_percentage": 75.3,
        "projected_attended": 67,
        "projected_conducted": 92,
        "target_percentage": 75.0,
        "estimated_working_days": 3,
        "average_classes_per_day": 4.5,
        "instructional_day_count": 5,
        "achievable": True,
        "already_achieved": False,
    }

    rendered = renderer.render(
        tool_name="calculate_classes_needed",
        result=result_data,
        student_context=dummy_student,
    )

    assert "<b>Attendance Recovery Plan:</b>" in rendered
    assert "• <b>Consecutive Classes Needed:</b> <code>12</code> classes" in rendered
    assert "• <b>Estimated Working Days:</b> ~<code>3</code> days (approx.) (avg 4.5 classes/day across 5 instructional days)" in rendered
    assert "• <b>Projected Outcome:</b> <code>75.3%</code> (67/92 attended)" in rendered


def test_attendance_renderer_recovery_already_achieved():
    """Verify AttendanceRenderer renders clean notice when target is already achieved."""
    from app.intelligence.models.context import StudentProfile

    renderer = AttendanceRenderer()
    std_id = uuid4()
    dummy_student = StudentContext(
        student_id=std_id,
        profile=StudentProfile(student_id=std_id, name="Harsh"),
    )

    result_data = {
        "already_achieved": True,
        "achievable": True,
        "classes_needed": 0,
        "current_percentage": 82.0,
        "current_attended": 41,
        "current_conducted": 50,
        "target_percentage": 75.0,
    }

    rendered = renderer.render(
        tool_name="calculate_classes_needed",
        result=result_data,
        student_context=dummy_student,
    )

    assert "<b>Attendance Recovery Plan:</b>" in rendered
    assert "Attendance is currently <code>82.0%</code>, which meets or exceeds your <code>75.0%</code> target." in rendered


@pytest.mark.asyncio
async def test_weekly_schedule_intent_selection_not_monday_only():
    """Verify weekly schedule queries select get_week_schedule, not a single-day tool."""
    from app.intelligence.services.conversation import ConversationService
    from app.intelligence.models.context import StudentProfile

    service = ConversationService()
    std_id = uuid4()
    context = StudentContext(
        student_id=std_id,
        profile=StudentProfile(student_id=std_id, name="Harsh", has_timetable=True),
        conversation=ConversationContext(student_id=std_id),
    )

    queries = [
        "Show my complete timetable",
        "I want total week",
        "What is my schedule for the entire week",
        "Show me my full timetable",
        "Show week schedule",
    ]

    for q in queries:
        res = await service._mock_interpret_intent(context, q)
        assert res.tool_request is not None, f"Expected tool request for query: {q}"
        assert res.tool_request["name"] == "get_week_schedule", (
            f"Query '{q}' selected '{res.tool_request['name']}' instead of 'get_week_schedule'!"
        )
