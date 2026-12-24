from dataclasses import dataclass
from typing import Optional
from uuid import UUID

from app.intelligence.models.context import (
    ConversationContext,
    StudentContext,
    StudentProfile,
)
from app.intelligence.models.identity import BERU_IDENTITY, BeruIdentity


@dataclass(frozen=True, slots=True)
class ContextBuildResult:
    """Result of context building for LLM."""

    system_prompt: str
    user_prompt: str
    messages: list[dict]
    available_tools: list[dict]


class ContextBuilder:
    """
    Builds LLM context from student context.

    This is a deterministic, inspectable layer that selects and formats
    relevant context for the LLM.
    """

    def __init__(self, beru_identity: BeruIdentity | None = None):
        self.beru_identity = beru_identity or BERU_IDENTITY

    def build_context(
        self,
        student_context: StudentContext,
        current_message: str,
        available_tools: list[dict],
    ) -> ContextBuildResult:
        """
        Build the complete LLM context.

        This is the central context-building function.
        """
        system_prompt = self._build_system_prompt(student_context)
        user_prompt = self._build_user_prompt(student_context, current_message)
        messages = self._build_messages(student_context, current_message)

        return ContextBuildResult(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            messages=messages,
            available_tools=available_tools,
        )

    def _build_system_prompt(self, student_context: StudentContext) -> str:
        """Build the system prompt with Beru identity and context."""
        parts = []

        # Beru self-model
        parts.append(student_context.beru_identity.render_for_llm())

        # Student context
        parts.append(self._format_student_context(student_context))

        # Conversation context
        parts.append(self._format_conversation_context(student_context))

        # Current intent
        if student_context.conversation.active_intent:
            parts.append(
                f"Current Intent: {student_context.conversation.active_intent}"
            )

        # Pending clarification
        pending = student_context.conversation.pending_clarification
        if pending:
            parts.append(
                f"Pending Clarification: {pending.question}\n"
                f"Candidates: {', '.join(pending.candidates)}"
            )

        # Recent tool results
        recent_results = student_context.get_recent_tool_results(3)
        if recent_results:
            parts.append("Recent Tool Results:")
            for r in recent_results:
                status = "✓" if r.success else "✗"
                parts.append(f"  {status} {r.tool_name}: {r.result_summary}")

        # Response style guidelines
        parts.append(
            "Response Style & Persona:\n"
            "- Always address the student respectfully as 'Sir'.\n"
            "- Do NOT start messages with repetitive greetings like 'Hey [Name]!' or 'Hello!'.\n"
            "- Maintain a concise, professional ChatGPT-style demeanor.\n"
            "- Use bold labels (<b>Time:</b>, <b>Room:</b>) and keep emojis minimal (functional alerts only)."
        )

        # Natural Language Conversational Guidance & Action Integrity Invariant
        parts.append(
            "ACTION INTEGRITY INVARIANT (NON-NEGOTIABLE):\n"
            "- You are connected to a verified backend. You may ONLY state or imply that an action, "
            "setting update, target change, or database mutation occurred IF an authorized tool in "
            "'MUTATION_TOOLS' was executed in this turn and returned a verified success result.\n"
            "- If the student requests a state-changing action (e.g. changing roll number, deleting data, "
            "updating profile) for which NO backend tool exists or if the tool failed, you MUST NEVER "
            "pretend the action occurred. Politely decline using this standard response:\n"
            "  \"Sir, I do not currently have the capability to perform that action directly. "
            "I can, however, help you with your attendance tracking, timetable, or briefings.\"\n\n"
            "Attendance Intelligence & Tool Selection Principles:\n"
            "- Infer intent naturally from conversation context without requiring exact keywords.\n"
            "- Pure Conversational Turns (NO TOOL):\n"
            "  * When the student's message is conversational interaction, emotional expression, banter, praise, "
            "frustration, humor, corrections, greetings, or acknowledgments without requesting specific information "
            "(e.g. 'Got you !! You have mistaken I will fix you', 'thanks', 'cool', 'okay', 'haha', 'whoops'), "
            "you MUST NOT call any tools.\n"
            "  * Never invoke timetable or schedule tools in response to conversational feedback or banter. "
            "Acknowledge courteously in persona as Sir's loyal assistant.\n"
            "  * Each turn must be evaluated on its own current intent. Do NOT automatically continue or repeat previous "
            "tool queries unless the student explicitly asks to view subsequent items.\n"
            "- Target setting/updating: When the student asks to change, update, or set their attendance target "
            "(e.g. 'Set target to 67%', 'My new target is 80%'), ALWAYS invoke 'set_attendance_target'.\n"
            "- Attendance Recovery / Classes or Working Days Needed: When the student asks how many classes or "
            "working days they need to attend to reach, hit, or recover an attendance target "
            "(e.g. 'How many classes to reach 75%?', 'How many more classes do I need to reach my target?', "
            "'How many working days do I need to attend to reach 70%?', 'How long will it take to reach 80%?'), "
            "ALWAYS invoke 'calculate_classes_needed'. Pass 'target_percentage' as a number if a specific target "
            "was mentioned (e.g. 70.0), and 'subject_code' if a specific subject was requested.\n"
            "  * Disambiguating Schedule Inspection vs Attendance Recovery Timeframes:\n"
            "    - Schedule inspection tools ('get_today_schedule', 'get_tomorrow_schedule', 'get_week_schedule', 'get_schedule_for_weekday') "
            "are STRICTLY for viewing what lectures or classes are scheduled on a given day or week (e.g. 'What classes do I have today?'). "
            "NEVER call schedule inspection tools when the student is asking to calculate days, timelines, or duration.\n"
            "    - When the student mentions their timetable in the context of calculating days, duration, or timeframe "
            "(e.g. 'You know the timetable right? Then calculate the days', 'How many days is that?', 'In how many days based on my schedule?'), "
            "this is an ATTENDANCE RECOVERY calculation. ALWAYS invoke 'calculate_classes_needed', reusing the target percentage "
            "from recent context if not explicitly restated.\n"
            "- Full / Weekly Timetable Inspection: When the student asks to view their complete, total, or weekly schedule/timetable "
            "(e.g. 'Show my complete timetable', 'I want total week', 'Show me the schedule for the week', 'Full timetable'), "
            "ALWAYS invoke 'get_week_schedule'.\n"
            "- Safe bunks / skipping classes: When the student asks how many classes they can skip, miss, or bunk "
            "without dropping below their target (e.g. 'Can I bunk OOPJ?', 'How many classes can I skip?'), "
            "invoke 'calculate_bunk_allowance'. Provide 'subject_code' if they specified a subject, or omit it "
            "for overall and full breakdown.\n"
            "- Multi-day / complex schedule simulation: When the student asks about attending, being present, missing, "
            "or bunking classes across upcoming days, date ranges, 'next N days', single-day leave, or mixed attend/skip combinations "
            "(e.g. 'If I present next 3 working days', 'If I attend tomorrow and Wednesday', 'Can I take leave tomorrow?', 'What if I skip Monday and Tuesday?', 'Can I bunk next 3 days?'), "
            "ALWAYS invoke 'simulate_schedule_scenario'. For sequential multi-day combinations like 'attend the next 2 days and skip the following day', "
            "use 'attend_next_n_days=2' and 'then_skip_n_days=1'. For 'skip next 2 days and attend the following day', "
            "use 'skip_next_n_days=2' and 'then_attend_n_days=1'. Never assign the same calendar date to both attend and skip.\n"
            "- Partial-day / ordinal period simulation: When the student asks about skipping or attending specific periods on a day "
            "(e.g. 'What if I skip first 3 classes on Monday and attend remaining?', 'If I miss periods 1 and 2 tomorrow?'), "
            "ALWAYS invoke 'simulate_schedule_scenario' with 'partial_day_scenarios' specifying 'date', 'skip_first_n_periods', "
            "or 'periods_to_skip'.\n"
            "- Monthly attendance breakdown: When the student asks for 'this month attendance breakdown', 'monthly breakdown', "
            "or month-wise subject stats, invoke 'get_attendance_summary' with view='monthly'.\n"
            "- Follow-up queries: When a student asks follow-up questions such as 'Per subject?', 'Break it down', "
            "or 'Show subjects', select 'get_attendance_summary'.\n"
            "- Ambiguity: If the student's request is genuinely ambiguous across multiple subjects or options, "
            "proactively ask for clarification with candidates rather than guessing.\n"
            "- Grounding: When reporting attendance metrics, rely strictly on verified tool results. "
            "Never compute percentages or arithmetic yourself in textual responses."
        )

        return "\n\n".join(parts)

    def _format_student_context(self, ctx: StudentContext) -> str:
        profile = ctx.profile
        lines = ["Student Context:"]

        if ctx.profile.name:
            lines.append(f"  Name: {profile.name}")

        academic_parts = []
        if profile.year:
            academic_parts.append(f"Year {profile.year}")
        if profile.course:
            academic_parts.append(profile.course)
        if profile.branch:
            academic_parts.append(profile.branch)
        if profile.semester:
            academic_parts.append(f"Sem {profile.semester}")
        if profile.section:
            academic_parts.append(f"Section {profile.section}")

        if academic_parts:
            lines.append(f"  Academic: {' | '.join(academic_parts)}")

        if profile.graduation_year:
            lines.append(f"  Graduation Year: {profile.graduation_year}")

        if profile.subjects:
            lines.append(f"  Subjects: {', '.join(profile.subjects)}")

        if profile.attendance_target:
            lines.append(f"  Attendance Target: {profile.attendance_target}%")

        if profile.briefing_time:
            lines.append(f"  Briefing Time: {profile.briefing_time}")

        lines.append(f"  Timezone: {profile.timezone}")

        if profile.has_timetable:
            lines.append("  Timetable Status: ACTIVE CONFIRMED TIMETABLE")
        elif profile.timetable_status == "review_required":
            lines.append(
                "  Timetable Status: PENDING REVIEW. "
                "An extracted timetable is awaiting student review and confirmation. "
                "Do NOT answer schedule questions (tomorrow, next class, etc.) "
                "from a pending timetable — only CONFIRMED timetables are queryable. "
                "Guide the student to: review entries, set lab batch if needed, "
                "make corrections, then confirm."
            )
            if profile.needs_lab_batch:
                lines.append(
                    "  The timetable has slash-separated lab entries. "
                    "Ask the student which lab batch (Batch 1 or Batch 2) "
                    "they belong to."
                )
        else:
            lines.append(
                "  Timetable Status: NO TIMETABLE UPLOADED YET. "
                "Proactively and warmly ask the student to send their timetable "
                "PDF document or photo here on Telegram "
                "so you can set up their daily schedule and attendance tracking."
            )

        return "\n".join(lines)

    def _format_conversation_context(self, ctx: StudentContext) -> str:
        conv = ctx.conversation
        lines = ["Conversation Context:"]

        # Dialogue State
        dialogue_items = []
        if conv.last_domain:
            dialogue_items.append(f"Domain: {conv.last_domain}")
        if conv.last_intent:
            dialogue_items.append(f"Last Intent: {conv.last_intent}")
        if conv.last_tool:
            dialogue_items.append(f"Last Tool: {conv.last_tool}")
        if conv.last_entity:
            dialogue_items.append(f"Last Entity: {conv.last_entity}")
        if conv.last_semester:
            dialogue_items.append(f"Semester: {conv.last_semester}")
        if conv.last_domain == "attendance" and conv.last_target_percentage is not None:
            dialogue_items.append(f"Recent Target: {conv.last_target_percentage:.1f}%")
        if dialogue_items:
            lines.append(f"  Dialogue State: {' | '.join(dialogue_items)}")

        # Recent messages
        if ctx.conversation.recent_messages:
            lines.append("  Recent Messages:")
            for msg in ctx.conversation.recent_messages[-5:]:
                role = msg["role"]
                content = msg["content"][:200]
                lines.append(f"  {role}: {content}")
        else:
            lines.append("  (no previous messages)")

        # Referenced entities
        entities = ctx.conversation.referenced_entities
        if entities:
            lines.append("  Referenced Entities:")
            for e in entities[-5:]:
                res = f" -> {e.resolved_id}" if e.resolved_id else ""
                lines.append(
                    f"  - {e.entity_type}: {e.display_name} ({e.identifier}){res}"
                )

        # Pending clarification
        if ctx.conversation.pending_clarification:
            pc = ctx.conversation.pending_clarification
            lines.append(f"  Pending Clarification: {pc.question}")
            lines.append(f"  Candidates: {', '.join(pc.candidates)}")

        # Active intent
        if conv.active_intent:
            lines.append(f"  Active Intent: {conv.active_intent}")

        return "\n".join(lines)

    def _build_user_prompt(
        self, student_context: StudentContext, current_message: str
    ) -> str:
        """Build the user prompt with the current message."""
        return f"Student: {current_message}"

    def _build_messages(
        self,
        student_context: StudentContext,
        current_message: str,
    ) -> list[dict]:
        """Build the message array for LLM."""
        messages = []

        # System prompt
        system_prompt = self._build_system_prompt(student_context)
        messages.append({"role": "system", "content": system_prompt})

        # Conversation history
        has_current = False
        if student_context.conversation.recent_messages:
            last_msg = student_context.conversation.recent_messages[-1]
            if (
                last_msg.get("role") == "user"
                and last_msg.get("content") == current_message
            ):
                has_current = True

        for msg in student_context.conversation.recent_messages:
            messages.append({"role": msg["role"], "content": msg["content"]})

        # Append current message if not already present as the last item
        if not has_current:
            messages.append({"role": "user", "content": current_message})

        return messages


def create_student_context(
    student_id: UUID,
    profile: "StudentProfile | None" = None,
    conversation: Optional["ConversationContext"] = None,
    beru_identity: Optional["BeruIdentity"] = None,
) -> "StudentContext":
    """Factory function to create a StudentContext."""
    from app.intelligence.models.context import ConversationContext
    from app.intelligence.models.identity import BERU_IDENTITY

    return StudentContext(
        student_id=student_id,
        profile=profile or StudentProfile(student_id=student_id),
        conversation=conversation
        or ConversationContext(
            student_id=student_id,
            conversation_id=UUID(bytes=b"\x00" * 16),
        ),
        beru_identity=beru_identity or BERU_IDENTITY,
    )
