"""V1 Minimal Attendance-Only AI Assistant API.

Security & scope guarantees:
- Protected by `require_csrf` (authenticated web session + exact Origin + CSRF token).
- Strictly read-only, attendance-only 9-tool allowlist (zero DB mutations, zero portal
  sync/connect, zero timetable/briefing tools).
- Action Integrity & Calculation Integrity guards ported from legacy Beru:
  state-mutation requests are intercepted before calling the LLM, ungrounded
  percentage projections without tool execution are blocked, and verified tool
  outputs are rendered deterministically in plain text (zero paraphrasing drift,
  50% fewer LLM requests/tokens).
- Data minimization for backend context: ONLY non-identifying attendance counts,
  percentages, and subject names are attached by the backend. Never attaches
  student_id, user_id, roll_number, email, cookies, passwords, API keys, or raw
  HTML/JSON. Note: free-form user question text is forwarded to the LLM after
  best-effort secret redaction (regex cannot guarantee absolute detection if a
  user pastes arbitrary secrets).
- Read transaction is committed before calling the external LLM provider.
- Single configured LLM provider; any provider error returns HTTP 503 with a static
  message and never breaks the dashboard or calculator.
- Zero persistent conversation-history storage.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.attendance import _get_target, _target_status
from app.core.structured_logging import log_event, redact_secrets
from app.integrations.portal.subject_catalog import resolve_subject_display_name
from app.intelligence.providers import LLMMessage, LLMProvider, create_llm_provider
from app.intelligence.services.attendance_service import (
    AttendanceService,
    calculate_percentage,
    calculate_recovery,
    exact_is_below_target,
    exact_safe_bunks,
    round_percentage,
    simulate_absence,
)
from app.intelligence.services.conversation import (
    contains_ungrounded_attendance_calculation,
    is_state_mutation_intent,
)
from app.repositories.subject_alias import SubjectAliasRepository
from app.security.persistent_rate_limit import (
    check_persistent_limit,
    student_bucket_key,
)
from app.security.web_auth import (
    AuthenticatedWebSession,
    get_db,
    require_csrf,
)

logger = logging.getLogger("beru.assistant")
router = APIRouter(prefix="/api/v1/assistant", tags=["assistant"])

ASSISTANT_RATE_LIMIT_MAX_REQUESTS = 20
ASSISTANT_RATE_LIMIT_WINDOW_SECONDS = 60
_MAX_TOOL_CALLS_PER_TURN = 4

_SYSTEM_PROMPT = (
    "You are Beru, a concise college attendance assistant.\n"
    "You ONLY answer attendance questions using the provided read-only tools.\n"
    "Never invent attendance numbers, percentages, bunk counts, or recovery counts.\n"
    "Always base numeric answers strictly on tool outputs returned by the backend.\n"
    "Never describe safe_bunks as classes you can skip tomorrow; it is total future bunk allowance under current totals.\n"
    "V1 does not have your timetable. If the student asks about skipping tomorrow or next day without giving a class count, "
    "do NOT guess future_miss — politely ask how many classes are scheduled that day.\n"
    "When the user asks about a subject by name, shortform, or acronym (such as DBMS, OS, DAA, maths), "
    "map it to the exact subject_code from the subject directory below when calling a subject tool.\n"
    "If a subject is ambiguous or not found, list the matching or available subjects clearly and ask which code they meant.\n"
    "If a question is outside attendance (timetable, portal login, account changes, general chat), "
    "politely explain that you currently handle attendance questions only.\n"
    "Respond in concise, plain text without Markdown formatting (no **, *, #, or backticks). "
    "Use short lines or simple dashes for lists."
)

READ_ONLY_ATTENDANCE_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_subjects",
            "description": "List all synced subject codes and display names for the student.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_attendance_summary",
            "description": "Get overall attendance plus all subjects with attended, conducted, percentage, status, safe bunks, and monthly data.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_percentage": {
                        "anyOf": [
                            {"type": "number", "minimum": 1, "maximum": 100},
                            {"type": "null"},
                        ]
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_attendance_extremes",
            "description": "Get the highest and lowest attendance subjects (preserving exact ties).",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_percentage": {
                        "anyOf": [
                            {"type": "number", "minimum": 1, "maximum": 100},
                            {"type": "null"},
                        ]
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_overall_attendance",
            "description": "Get overall attended, conducted, percentage, status, safe bunks, and classes needed.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_subject_attendance",
            "description": "Get attendance details for a single subject by code or partial name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "Subject code or name (e.g., MATH101 or Mathematics)."}
                },
                "required": ["subject"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_subjects_below_target",
            "description": "List subjects strictly below a target percentage (defaults to the student's target).",
            "parameters": {
                "type": "object",
                "properties": {
                    "threshold_percentage": {
                        "anyOf": [
                            {"type": "number", "minimum": 1, "maximum": 100},
                            {"type": "null"},
                        ]
                    }
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate_safe_bunks",
            "description": "Calculate maximum consecutive future classes that can be missed safely without dropping below target.",
            "parameters": {
                "type": "object",
                "properties": {
                    "subject": {
                        "anyOf": [
                            {"type": "string"},
                            {"type": "null"},
                        ],
                        "description": "Optional subject code or name. Omit or pass null for overall.",
                    },
                    "target_percentage": {
                        "anyOf": [
                            {"type": "number", "minimum": 1, "maximum": 100},
                            {"type": "null"},
                        ]
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate_required_classes",
            "description": "Calculate minimum consecutive future classes needed to reach target percentage.",
            "parameters": {
                "type": "object",
                "properties": {
                    "subject": {
                        "anyOf": [
                            {"type": "string"},
                            {"type": "null"},
                        ],
                        "description": "Optional subject code or name. Omit or pass null for overall.",
                    },
                    "target_percentage": {
                        "anyOf": [
                            {"type": "number", "minimum": 1, "maximum": 100},
                            {"type": "null"},
                        ]
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "simulate_what_if",
            "description": "Simulate attending and/or missing future classes without changing actual attendance.",
            "parameters": {
                "type": "object",
                "properties": {
                    "subject": {
                        "anyOf": [
                            {"type": "string"},
                            {"type": "null"},
                        ],
                        "description": "Optional subject code or name. Omit or pass null for overall.",
                    },
                    "future_attend": {
                        "anyOf": [
                            {"type": "integer", "minimum": 0, "maximum": 1000},
                            {"type": "null"},
                        ]
                    },
                    "future_miss": {
                        "anyOf": [
                            {"type": "integer", "minimum": 0, "maximum": 1000},
                            {"type": "null"},
                        ]
                    },
                    "target_percentage": {
                        "anyOf": [
                            {"type": "number", "minimum": 1, "maximum": 100},
                            {"type": "null"},
                        ]
                    },
                },
                "additionalProperties": False,
            },
        },
    },
]

_ALLOWED_TOOL_NAMES = frozenset(
    t["function"]["name"] for t in READ_ONLY_ATTENDANCE_TOOLS
)


@dataclass(frozen=True, slots=True)
class _MinimizedSubject:
    subject_code: str
    subject_name: str
    attended: int
    conducted: int
    monthly_attended: int | None = None
    monthly_conducted: int | None = None
    monthly_period: str | None = None


@dataclass(frozen=True, slots=True)
class _MinimizedAttendance:
    target_percentage: float
    overall_attended: int
    overall_conducted: int
    subjects: tuple[_MinimizedSubject, ...]
    monthly_attended: int | None = None
    monthly_conducted: int | None = None
    monthly_period: str | None = None


class DialogueState(BaseModel):
    """Compact, non-identifying slot state (~25 tokens) maintained in client JS memory only."""

    pending_action: Literal["what_if", "safe_bunks", "required_classes", "subject_lookup"] | None = None
    last_subject_code: str | None = Field(default=None, max_length=20)
    last_future_attend: int | None = Field(default=None, ge=0, le=1000)
    last_future_miss: int | None = Field(default=None, ge=0, le=1000)
    last_target_percentage: float | None = Field(default=None, ge=1.0, le=100.0)


class AssistantAskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    state: DialogueState | None = None


_WORD_NUMBERS: dict[str, int] = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_CLASS_COUNT_EXTRACT_RE = re.compile(
    r"\b(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:class|classes|period|periods|lecture|lectures|hour|hours)\b",
    re.IGNORECASE,
)
_BARE_INT_RE = re.compile(r"^\s*(\d{1,3})\s*$")
_OVERALL_WORD_RE = re.compile(r"\b(overall|total|all|everything)\b", re.IGNORECASE)


def _extract_class_count(text: str) -> int | None:
    m = _CLASS_COUNT_EXTRACT_RE.search(text)
    if m:
        raw = m.group(1).lower()
        val = int(raw) if raw.isdigit() else _WORD_NUMBERS.get(raw)
        if val is not None and 0 <= val <= 1000:
            return val
    m_bare = _BARE_INT_RE.match(text)
    if m_bare:
        val = int(m_bare.group(1))
        if 0 <= val <= 1000:
            return val
    return None


def _state_to_dict(state: DialogueState) -> dict[str, Any]:
    return {
        "pending_action": state.pending_action,
        "last_subject_code": state.last_subject_code,
        "last_future_attend": state.last_future_attend,
        "last_future_miss": state.last_future_miss,
        "last_target_percentage": state.last_target_percentage,
    }


def _next_state_from_tools(
    prev: DialogueState,
    tool_results: list[dict[str, Any]],
) -> DialogueState:
    last_code = prev.last_subject_code
    last_att = prev.last_future_attend
    last_miss = prev.last_future_miss
    last_target = prev.last_target_percentage
    for item in tool_results:
        out = item.get("output") or {}
        if out.get("error"):
            continue
        code = out.get("subject_code")
        if isinstance(code, str) and code.strip():
            last_code = code.strip().upper()[:20]
        elif out.get("scope") == "overall":
            last_code = None
        if isinstance(out.get("future_attend"), int):
            last_att = out["future_attend"]
        if isinstance(out.get("future_miss"), int):
            last_miss = out["future_miss"]
        if isinstance(out.get("target_percentage"), (int, float)):
            last_target = float(out["target_percentage"])
    return DialogueState(
        pending_action=None,
        last_subject_code=last_code,
        last_future_attend=last_att,
        last_future_miss=last_miss,
        last_target_percentage=last_target,
    )


async def get_assistant_llm_provider() -> AsyncIterator[LLMProvider | None]:
    """Yield the configured LLM provider and guarantee closure on every request exit."""
    try:
        provider = await create_llm_provider()
    except Exception:
        log_event(
            logger,
            logging.WARNING,
            "assistant_provider_init_error",
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error_code": "ASSISTANT_UNAVAILABLE",
                "message": "The AI assistant is temporarily unavailable. Your dashboard and calculator still work normally.",
            },
        ) from None

    try:
        yield provider
    finally:
        if provider is not None:
            try:
                await provider.close()
            except Exception:
                pass


def _clamp_target(raw: Any, default: float) -> float:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        if 1.0 <= val <= 100.0:
            return val
    return default


def _clamp_nonneg_int(raw: Any, maximum: int = 1000) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return max(0, min(raw, maximum))
    return 0


_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_STOP_WORDS = frozenset({"of", "and", "for", "to", "in", "the", "with", "on", "a", "an"})


def _sanitize_outbound_subject_label(label: str, fallback_code: str) -> str:
    """Scrub emails and secret patterns before any subject label leaves the backend."""
    cleaned = redact_secrets(label)
    if _EMAIL_RE.search(cleaned):
        cleaned = _EMAIL_RE.sub("", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" -,:()")
    if not cleaned or "[REDACTED]" in cleaned:
        return fallback_code
    return cleaned
_SHORTWORD_MAP: dict[str, str] = {
    "math": "mathematics",
    "maths": "mathematics",
    "algo": "algorithms",
    "algos": "algorithms",
    "prob": "probability",
    "stats": "statistics",
    "stat": "statistics",
    "lab": "laboratory",
    "intro": "introduction",
    "comp": "computer",
}
# Well-known compound acronyms where a single word contributes two initials
# (e.g., "Database" -> "DB" in "DBMS").
_COMPOUND_WORD_INITIALS: dict[str, str] = {
    "database": "db",
    "databases": "db",
    "cybersecurity": "cs",
    "microprocessor": "mp",
    "microprocessors": "mp",
    "microcontroller": "mc",
    "microcontrollers": "mc",
}


def _norm_alnum(text: str) -> str:
    return _ALNUM_RE.sub("", text.casefold())


def _norm_words(text: str) -> list[str]:
    raw_tokens = [t for t in _ALNUM_RE.split(text.casefold()) if t]
    return [_SHORTWORD_MAP.get(t, t) for t in raw_tokens]


def _word_initial(word: str, *, compound: bool = False) -> str:
    if compound and word in _COMPOUND_WORD_INITIALS:
        return _COMPOUND_WORD_INITIALS[word]
    return word[0]


def _subject_acronyms(name: str) -> set[str]:
    """Generate deterministic acronym forms for a subject display name.

    Examples:
    - "Database Management Systems" -> {"dms", "dbms"}
    - "Database Management Systems Laboratory" -> {"dmsl", "dbmsl", "dmslab", "dbmslab", ...}
    - "Design and Analysis of Algorithms" -> {"daa"}
    """
    words = _norm_words(name)
    content = [w for w in words if w not in _STOP_WORDS]
    if not content:
        return set()
    forms: set[str] = {
        "".join(_word_initial(w, compound=False) for w in content),
        "".join(_word_initial(w, compound=True) for w in content),
    }
    # Also support trailing lab/laboratory compound forms like "dbms lab" -> "dbmslab"
    if content[-1] in ("laboratory", "lab") and len(content) >= 2:
        for compound in (False, True):
            base = "".join(_word_initial(w, compound=compound) for w in content[:-1])
            forms.add(f"{base}lab")
            forms.add(f"{base}laboratory")
    return forms


def _available_subjects_list(subjects: tuple[_MinimizedSubject, ...]) -> list[dict[str, str]]:
    return [
        {"subject_code": s.subject_code, "subject_name": s.subject_name}
        for s in subjects
    ]


def _match_subject(
    subjects: tuple[_MinimizedSubject, ...], query: str
) -> tuple[_MinimizedSubject | None, list[_MinimizedSubject]]:
    """Match a student's query against subject codes, names, acronyms, and shortforms."""
    q_raw = query.strip()
    if not q_raw:
        return None, []
    q_cf = q_raw.casefold()
    q_alnum = _norm_alnum(q_raw)
    q_words = _norm_words(q_raw)
    q_norm_phrase = "".join(q_words)
    # 0. Exact case-insensitive code or display name (handles non-ASCII-only names like "गणित")
    raw_exact = [
        s
        for s in subjects
        if s.subject_code.strip().casefold() == q_cf
        or s.subject_name.strip().casefold() == q_cf
    ]
    if len(raw_exact) == 1:
        return raw_exact[0], []
    if len(raw_exact) > 1:
        return None, raw_exact[:5]

    if not q_alnum:
        return None, []

    # 1. Exact code or display name (alphanumeric-normalized)
    exact = [
        s
        for s in subjects
        if _norm_alnum(s.subject_code) == q_alnum
        or _norm_alnum(s.subject_name) == q_alnum
        or "".join(_norm_words(s.subject_name)) == q_norm_phrase
    ]
    if len(exact) == 1:
        return exact[0], []
    if len(exact) > 1:
        return None, exact[:5]

    # 2. Acronym / compound shortform match (e.g., "dbms", "os", "daa", "dbms lab")
    acronym_matches: list[_MinimizedSubject] = []
    for s in subjects:
        name_words = _norm_words(s.subject_name)
        name_content = [w for w in name_words if w not in _STOP_WORDS]
        acros = _subject_acronyms(s.subject_name)
        if q_alnum in acros or q_norm_phrase in acros:
            acronym_matches.append(s)
            continue
        # Theory+Lab pair: querying "dbms" should also surface "Database Management Systems Lab"
        if (
            len(q_alnum) >= 2
            and len(name_content) >= 2
            and name_content[-1] in ("laboratory", "lab")
            and q_alnum
            in {
                "".join(_word_initial(w, compound=False) for w in name_content[:-1]),
                "".join(_word_initial(w, compound=True) for w in name_content[:-1]),
            }
        ):
            acronym_matches.append(s)

    if len(acronym_matches) == 1:
        return acronym_matches[0], []
    if len(acronym_matches) > 1:
        return None, acronym_matches[:5]

    # 3. Normalized substring / word-prefix match on code or display name
    partial: list[_MinimizedSubject] = []
    for s in subjects:
        code_alnum = _norm_alnum(s.subject_code)
        name_alnum = _norm_alnum(s.subject_name)
        name_norm_joined = "".join(_norm_words(s.subject_name))
        name_words = _norm_words(s.subject_name)
        if (
            q_alnum in code_alnum
            or q_alnum in name_alnum
            or (q_norm_phrase and q_norm_phrase in name_norm_joined)
            or (
                q_words
                and all(any(nw.startswith(qw) for nw in name_words) for qw in q_words)
            )
        ):
            partial.append(s)

    if len(partial) == 1:
        return partial[0], []
    if len(partial) > 1:
        return None, partial[:5]
    return None, []


def _metrics_dict(
    attended: int,
    conducted: int,
    target: float,
    *,
    label: str,
    subject_code: str | None = None,
    monthly_attended: int | None = None,
    monthly_conducted: int | None = None,
    monthly_period: str | None = None,
) -> dict[str, Any]:
    pct = round_percentage(calculate_percentage(attended, conducted)) if conducted > 0 else 0.0
    st = _target_status(attended, conducted, target)
    if conducted == 0:
        safe_bunks = 0
        classes_needed: int | None = None
        achievable = True
    elif st == "below":
        safe_bunks = 0
        rec = calculate_recovery(attended, conducted, target)
        classes_needed = rec.classes_needed
        achievable = rec.achievable
    else:
        safe_bunks = exact_safe_bunks(attended, conducted, target)
        classes_needed = 0
        achievable = True

    out: dict[str, Any] = {
        "scope": label,
        "attended": attended,
        "conducted": conducted,
        "percentage": pct,
        "target_percentage": target,
        "difference": round(pct - target, 2) if conducted > 0 else 0.0,
        "status": st,
        "safe_bunks": safe_bunks,
        "classes_needed": classes_needed,
        "achievable": achievable,
    }
    if subject_code is not None:
        out["subject_code"] = subject_code
    if monthly_attended is not None and monthly_conducted is not None and monthly_conducted > 0:
        out["monthly_attended"] = monthly_attended
        out["monthly_conducted"] = monthly_conducted
        out["monthly_percentage"] = round_percentage(
            calculate_percentage(monthly_attended, monthly_conducted)
        )
        if monthly_period:
            out["monthly_period"] = monthly_period
    return out


def _ambiguous_payload(
    candidates: list[_MinimizedSubject],
    target: float,
) -> dict[str, Any]:
    """Return structured candidate matches, including compact metrics when <= 3 match."""
    matches: list[dict[str, Any]] = []
    include_metrics = len(candidates) <= 3
    for s in candidates:
        if include_metrics:
            matches.append(
                _metrics_dict(
                    s.attended,
                    s.conducted,
                    target,
                    label=s.subject_name,
                    subject_code=s.subject_code,
                )
            )
        else:
            matches.append(
                {"subject_code": s.subject_code, "subject_name": s.subject_name}
            )
    return {"error": "ambiguous_subject", "matches": matches}


def _execute_readonly_tool(
    name: str,
    arguments: dict[str, Any],
    data: _MinimizedAttendance,
) -> dict[str, Any]:
    """Execute one allowlisted read-only attendance tool strictly in memory."""
    if name not in _ALLOWED_TOOL_NAMES:
        return {"error": "tool_not_allowed"}

    target = _clamp_target(arguments.get("target_percentage"), data.target_percentage)

    if name == "list_subjects":
        listed = _available_subjects_list(data.subjects)
        return {"count": len(listed), "subjects": listed}

    if name == "get_attendance_summary":
        overall = _metrics_dict(
            data.overall_attended,
            data.overall_conducted,
            target,
            label="overall",
            monthly_attended=data.monthly_attended,
            monthly_conducted=data.monthly_conducted,
            monthly_period=data.monthly_period,
        )
        subj_items = [
            _metrics_dict(
                s.attended,
                s.conducted,
                target,
                label=s.subject_name,
                subject_code=s.subject_code,
                monthly_attended=s.monthly_attended,
                monthly_conducted=s.monthly_conducted,
                monthly_period=s.monthly_period,
            )
            for s in data.subjects
        ]
        subj_items.sort(key=lambda item: item["percentage"])
        return {
            "target_percentage": target,
            "overall": overall,
            "subjects": subj_items,
        }

    if name == "get_attendance_extremes":
        conducted_subjects = [s for s in data.subjects if s.conducted > 0]
        if not conducted_subjects:
            return {"available": False, "highest": [], "lowest": []}
        # Compare exact ratios via Fraction-like cross multiplication / Decimal
        pct_pairs = [
            (calculate_percentage(s.attended, s.conducted), s)
            for s in conducted_subjects
        ]
        max_pct = max(p for p, _ in pct_pairs)
        min_pct = min(p for p, _ in pct_pairs)
        highest = [
            _metrics_dict(
                s.attended,
                s.conducted,
                target,
                label=s.subject_name,
                subject_code=s.subject_code,
                monthly_attended=s.monthly_attended,
                monthly_conducted=s.monthly_conducted,
                monthly_period=s.monthly_period,
            )
            for p, s in pct_pairs
            if p == max_pct
        ]
        lowest = [
            _metrics_dict(
                s.attended,
                s.conducted,
                target,
                label=s.subject_name,
                subject_code=s.subject_code,
                monthly_attended=s.monthly_attended,
                monthly_conducted=s.monthly_conducted,
                monthly_period=s.monthly_period,
            )
            for p, s in pct_pairs
            if p == min_pct
        ]
        return {
            "available": True,
            "target_percentage": target,
            "highest": highest,
            "lowest": lowest,
        }

    if name == "get_overall_attendance":
        return _metrics_dict(
            data.overall_attended,
            data.overall_conducted,
            target,
            label="overall",
            monthly_attended=data.monthly_attended,
            monthly_conducted=data.monthly_conducted,
            monthly_period=data.monthly_period,
        )

    if name == "get_subject_attendance":
        subj_query = arguments.get("subject")
        if not isinstance(subj_query, str) or not subj_query.strip():
            return {"error": "subject_required"}
        match, candidates = _match_subject(data.subjects, subj_query)
        if candidates:
            return _ambiguous_payload(candidates, target)
        if match is None:
            return {
                "error": "subject_not_found",
                "available_subjects": _available_subjects_list(data.subjects),
            }
        return _metrics_dict(
            match.attended,
            match.conducted,
            target,
            label=match.subject_name,
            subject_code=match.subject_code,
            monthly_attended=match.monthly_attended,
            monthly_conducted=match.monthly_conducted,
            monthly_period=match.monthly_period,
        )

    if name == "list_subjects_below_target":
        threshold = _clamp_target(arguments.get("threshold_percentage"), data.target_percentage)
        below = [
            _metrics_dict(
                s.attended,
                s.conducted,
                threshold,
                label=s.subject_name,
                subject_code=s.subject_code,
            )
            for s in data.subjects
            if s.conducted > 0 and exact_is_below_target(s.attended, s.conducted, threshold)
        ]
        below.sort(key=lambda item: item["percentage"])
        return {
            "threshold_percentage": threshold,
            "count": len(below),
            "subjects": below,
        }

    # Resolve optional subject scope for bunk / recovery / what-if tools
    subj_arg = arguments.get("subject")
    if isinstance(subj_arg, str) and subj_arg.strip():
        match, candidates = _match_subject(data.subjects, subj_arg)
        if candidates:
            return _ambiguous_payload(candidates, target)
        if match is None:
            return {
                "error": "subject_not_found",
                "available_subjects": _available_subjects_list(data.subjects),
            }
        att, cond, label, code = match.attended, match.conducted, match.subject_name, match.subject_code
    else:
        att, cond, label, code = data.overall_attended, data.overall_conducted, "overall", None

    if name in ("calculate_safe_bunks", "calculate_required_classes"):
        return _metrics_dict(att, cond, target, label=label, subject_code=code)

    # simulate_what_if
    future_attend = _clamp_nonneg_int(arguments.get("future_attend"))
    future_miss = _clamp_nonneg_int(arguments.get("future_miss"))
    future_total = future_attend + future_miss
    sim = simulate_absence(att, cond, future_total, future_miss)
    proj_status = _target_status(sim.projected_attended, sim.projected_conducted, target)
    if sim.projected_conducted == 0:
        proj_safe_bunks = 0
        proj_classes_needed: int | None = None
        proj_achievable = True
    elif proj_status == "below":
        proj_safe_bunks = 0
        proj_rec = calculate_recovery(sim.projected_attended, sim.projected_conducted, target)
        proj_classes_needed = proj_rec.classes_needed
        proj_achievable = proj_rec.achievable
    else:
        proj_safe_bunks = exact_safe_bunks(sim.projected_attended, sim.projected_conducted, target)
        proj_classes_needed = 0
        proj_achievable = True

    res: dict[str, Any] = {
        "scope": label,
        "current_attended": att,
        "current_conducted": cond,
        "current_percentage": sim.current_percentage,
        "future_attend": future_attend,
        "future_miss": future_miss,
        "projected_attended": sim.projected_attended,
        "projected_conducted": sim.projected_conducted,
        "projected_percentage": sim.projected_percentage,
        "delta_percentage": round(sim.projected_percentage - sim.current_percentage, 2),
        "target_percentage": target,
        "status": proj_status,
        "projected_safe_bunks": proj_safe_bunks,
        "projected_classes_needed": proj_classes_needed,
        "projected_achievable": proj_achievable,
    }
    if code is not None:
        res["subject_code"] = code
    return res


def _format_label(scope: str, subject_code: str | None = None) -> str:
    if scope == "overall":
        return "Overall attendance"
    if subject_code and scope != subject_code:
        return f"{scope} ({subject_code})"
    return scope


def _format_metrics_line(out: dict[str, Any], *, heading: bool = True) -> str:
    label = _format_label(str(out.get("scope", "overall")), out.get("subject_code"))
    att = int(out.get("attended", 0))
    cond = int(out.get("conducted", 0))
    pct = float(out.get("percentage", 0.0))
    target = float(out.get("target_percentage", 75.0))
    st = str(out.get("status", "unavailable"))
    if cond == 0:
        return f"{label}: no classes conducted yet."

    parts = [f"{label}: {pct:.2f}% ({att}/{cond})"]
    if st == "below":
        needed = out.get("classes_needed")
        if out.get("achievable") and isinstance(needed, int):
            noun = "class" if needed == 1 else "classes"
            parts.append(f"below {target:g}% — attend {needed} consecutive {noun} to reach {target:g}%.")
        else:
            parts.append(f"below {target:g}% — target not achievable after missed classes.")
    elif st == "at_target":
        bunks = int(out.get("safe_bunks", 0))
        parts.append(f"at {target:g}% target ({bunks} safe bunks).")
    else:
        bunks = int(out.get("safe_bunks", 0))
        noun = "class" if bunks == 1 else "classes"
        parts.append(f"above {target:g}% — {bunks} safe {noun} remaining under current totals.")

    if heading and "monthly_percentage" in out:
        m_pct = float(out["monthly_percentage"])
        m_att = int(out["monthly_attended"])
        m_cond = int(out["monthly_conducted"])
        m_period = f" ({out['monthly_period']})" if out.get("monthly_period") else ""
        parts.append(f"Monthly{m_period}: {m_pct:.2f}% ({m_att}/{m_cond}).")
    return " ".join(parts)


def _render_tool_result_plain(tool_name: str, out: dict[str, Any]) -> str:
    """Deterministically render a verified tool output in clean plain text (no Markdown)."""
    err = out.get("error")
    if err == "subject_not_found":
        avail = out.get("available_subjects") or []
        if avail:
            names = ", ".join(
                _format_label(str(s.get("subject_name", "")), str(s.get("subject_code", "")))
                for s in avail
            )
            return f"I could not find that subject. Available subjects: {names}."
        return "I could not find that subject in your synced attendance."
    if err == "ambiguous_subject":
        matches = out.get("matches") or []
        lines = ["More than one subject matched:"]
        for m in matches:
            if "percentage" in m:
                lines.append(f"- {_format_metrics_line(m, heading=False)}")
            else:
                lines.append(
                    f"- {_format_label(str(m.get('subject_name', '')), str(m.get('subject_code', '')))}"
                )
        return "\n".join(lines)
    if err:
        return "I could not complete that attendance lookup. Please specify a valid subject code or name."

    if tool_name == "list_subjects":
        subjects = out.get("subjects") or []
        if not subjects:
            return "No subjects are synced yet."
        lines = [f"Synced subjects ({len(subjects)}):"]
        for s in subjects:
            lines.append(
                f"- {_format_label(str(s.get('subject_name', '')), str(s.get('subject_code', '')))}"
            )
        return "\n".join(lines)

    if tool_name == "get_attendance_summary":
        overall = out.get("overall") or {}
        subjects = out.get("subjects") or []
        lines = [_format_metrics_line(overall, heading=True)]
        if subjects:
            lines.append("Subject-wise:")
            for s in subjects:
                lines.append(f"- {_format_metrics_line(s, heading=True)}")
        return "\n".join(lines)

    if tool_name == "get_attendance_extremes":
        if not out.get("available"):
            return "No conducted classes are synced yet to compare subjects."
        highest = out.get("highest") or []
        lowest = out.get("lowest") or []
        lines = ["Highest attendance:"]
        for s in highest:
            lines.append(f"- {_format_metrics_line(s, heading=False)}")
        lines.append("Lowest attendance:")
        for s in lowest:
            lines.append(f"- {_format_metrics_line(s, heading=False)}")
        return "\n".join(lines)

    if tool_name == "list_subjects_below_target":
        threshold = float(out.get("threshold_percentage", 75.0))
        items = out.get("subjects") or []
        if not items:
            return f"Good news — no subjects are below {threshold:g}%."
        lines = [f"Subjects below {threshold:g}% ({len(items)}):"]
        for s in items:
            lines.append(f"- {_format_metrics_line(s, heading=False)}")
        return "\n".join(lines)

    if tool_name == "simulate_what_if":
        label = _format_label(str(out.get("scope", "overall")), out.get("subject_code"))
        curr_pct = float(out.get("current_percentage", 0.0))
        proj_pct = float(out.get("projected_percentage", 0.0))
        proj_att = int(out.get("projected_attended", 0))
        proj_cond = int(out.get("projected_conducted", 0))
        delta = float(out.get("delta_percentage", proj_pct - curr_pct))
        f_att = int(out.get("future_attend", 0))
        f_miss = int(out.get("future_miss", 0))
        target = float(out.get("target_percentage", 75.0))
        st = str(out.get("status", "unavailable"))
        action_parts = []
        if f_att:
            action_parts.append(f"attending {f_att}")
        if f_miss:
            action_parts.append(f"missing {f_miss}")
        action_str = " and ".join(action_parts) or "no future changes"
        line = (
            f"{label} after {action_str}: {curr_pct:.2f}% -> {proj_pct:.2f}% "
            f"({proj_att}/{proj_cond}, {delta:+.2f}%)."
        )
        if st == "unavailable" or proj_cond == 0:
            line = f"{label}: no classes have been conducted yet."
        elif st == "below":
            needed = out.get("projected_classes_needed")
            if out.get("projected_achievable") and isinstance(needed, int):
                noun = "class" if needed == 1 else "classes"
                line += f" Below {target:g}% — you would need {needed} consecutive {noun} to recover."
            else:
                line += f" Below {target:g}% — target would not be achievable."
        else:
            bunks = int(out.get("projected_safe_bunks", 0))
            noun = "class" if bunks == 1 else "classes"
            line += f" Still meets {target:g}% with {bunks} safe {noun} remaining."
        return line

    return _format_metrics_line(out)


def _render_tool_results_plain(tool_results: list[dict[str, Any]]) -> str:
    blocks = [
        _render_tool_result_plain(str(item["tool"]), item["output"])
        for item in tool_results
    ]
    return "\n\n".join(b for b in blocks if b).strip()


_TIMETABLE_DAY_SKIP_RE = re.compile(
    r"\b(skip|bunk|miss)\b.*\b(tomorrow|next day|today|monday|tuesday|wednesday|thursday|friday|saturday)\b",
    re.IGNORECASE,
)
_EXPLICIT_CLASS_COUNT_RE = re.compile(
    r"\b(?:\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:class|classes|period|periods|lecture|lectures|hour|hours)\b",
    re.IGNORECASE,
)
_HYPOTHETICAL_SIM_RE = re.compile(
    r"^\s*(?:if\s+i|what\s+if|suppose\s+i|assuming\s+i)\b",
    re.IGNORECASE,
)


@router.post("/ask")
async def ask_assistant(
    body: AssistantAskRequest,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_csrf)],
    llm_provider: Annotated[LLMProvider | None, Depends(get_assistant_llm_provider)],
) -> dict[str, Any]:
    """Answer an attendance question using read-only minimized snapshot tools."""
    response.headers["Cache-Control"] = "no-store"

    await check_persistent_limit(
        db,
        bucket_key=student_bucket_key("assistant", web_session.student_id),
        max_requests=ASSISTANT_RATE_LIMIT_MAX_REQUESTS,
        window_seconds=ASSISTANT_RATE_LIMIT_WINDOW_SECONDS,
        fail_closed_code="ASSISTANT_UNAVAILABLE",
    )

    question_clean = body.question.strip()
    incoming_state = body.state or DialogueState()

    # Action Integrity Guard (ported from legacy Beru): never let the LLM pretend to mutate state.
    # Allow hypothetical simulation questions ("If I miss 3 classes, how does my attendance change?").
    if is_state_mutation_intent(question_clean) and not _HYPOTHETICAL_SIM_RE.search(question_clean):
        await db.commit()
        return {
            "available": True,
            "answer": (
                "The assistant is read-only and cannot update your target or account settings. "
                "Please use Settings or the target control on Calculator to make changes."
            ),
            "tools_used": [],
            "results": [],
            "state": _state_to_dict(incoming_state),
        }

    # V1 has no timetable: avoid guessing period counts for "skip tomorrow / next day".
    if _TIMETABLE_DAY_SKIP_RE.search(question_clean) and not _EXPLICIT_CLASS_COUNT_RE.search(question_clean):
        await db.commit()
        pending_state = DialogueState(
            pending_action="what_if",
            last_subject_code=incoming_state.last_subject_code,
            last_future_attend=0,
            last_future_miss=None,
            last_target_percentage=incoming_state.last_target_percentage,
        )
        return {
            "available": True,
            "answer": (
                "I do not have your timetable in V1, so I cannot tell how many classes are scheduled that day. "
                "Tell me how many classes you plan to miss (for example, '6 classes' or 'What if I miss 6 classes?') and I will calculate it exactly."
            ),
            "tools_used": [],
            "results": [],
            "state": _state_to_dict(pending_state),
        }

    target = await _get_target(db, web_session.student_id)
    att_svc = AttendanceService(db)
    snapshot = await att_svc.get_latest_snapshot(
        str(web_session.student_id), auto_sync=False
    )

    if snapshot is None:
        await db.commit()
        return {
            "available": True,
            "answer": "No attendance data is synced yet. Connect your college portal and run a sync first.",
            "tools_used": [],
            "results": [],
        }

    aliases = await SubjectAliasRepository(db).list_for_student(web_session.student_id)
    overall_att, overall_cond, _pct, _legacy, _diff, _st, _gap = (
        att_svc._reconcile_snapshot_overall(snapshot, target)
    )
    minimized_subjects: list[_MinimizedSubject] = []
    subj_month_att_sum = 0
    subj_month_cond_sum = 0
    detected_period: str | None = None
    for s in snapshot.subjects:
        code_str = str(s.subject_code)
        display_name, _src = resolve_subject_display_name(
            s.subject_code,
            s.subject_name,
            aliases=aliases,
        )
        safe_name = _sanitize_outbound_subject_label(display_name, code_str)
        m_att = getattr(s, "monthly_attended", None)
        m_cond = getattr(s, "monthly_conducted", None)
        m_period = getattr(s, "monthly_period", None)
        if isinstance(m_att, int) and isinstance(m_cond, int) and m_cond > 0:
            subj_month_att_sum += m_att
            subj_month_cond_sum += m_cond
            if m_period and not detected_period:
                detected_period = str(m_period)
        minimized_subjects.append(
            _MinimizedSubject(
                subject_code=code_str,
                subject_name=safe_name,
                attended=int(s.cumulative_attended),
                conducted=int(s.cumulative_conducted),
                monthly_attended=m_att if isinstance(m_att, int) else None,
                monthly_conducted=m_cond if isinstance(m_cond, int) else None,
                monthly_period=str(m_period) if m_period else None,
            )
        )
    minimized = _MinimizedAttendance(
        target_percentage=target,
        overall_attended=overall_att,
        overall_conducted=overall_cond,
        subjects=tuple(minimized_subjects),
        monthly_attended=subj_month_att_sum if subj_month_cond_sum > 0 else None,
        monthly_conducted=subj_month_cond_sum if subj_month_cond_sum > 0 else None,
        monthly_period=detected_period,
    )
    # Close read transaction before any external LLM call
    await db.commit()

    # Validate any incoming subject code against the student's actual snapshot codes (prevents stale/injected slots)
    valid_codes = {s.subject_code.upper() for s in minimized.subjects}
    safe_last_code = (
        incoming_state.last_subject_code.upper()
        if incoming_state.last_subject_code
        and incoming_state.last_subject_code.upper() in valid_codes
        else None
    )
    sanitized_state = DialogueState(
        pending_action=incoming_state.pending_action,
        last_subject_code=safe_last_code,
        last_future_attend=incoming_state.last_future_attend,
        last_future_miss=incoming_state.last_future_miss,
        last_target_percentage=incoming_state.last_target_percentage,
    )

    # Zero-LLM resolution for pending structured follow-ups (e.g. "skip next day?" -> "6 classes" -> "overall")
    if sanitized_state.pending_action == "what_if":
        extracted_miss = _extract_class_count(question_clean)
        wants_overall = bool(_OVERALL_WORD_RE.search(question_clean))
        matched_subj, subj_candidates = (None, []) if wants_overall else _match_subject(minimized.subjects, question_clean)

        if extracted_miss is not None and (wants_overall or matched_subj is not None):
            sim_args: dict[str, Any] = {"future_miss": extracted_miss, "future_attend": 0}
            if matched_subj is not None:
                sim_args["subject"] = matched_subj.subject_code
            out = _execute_readonly_tool("simulate_what_if", sim_args, minimized)
            tr = [{"tool": "simulate_what_if", "output": out}]
            return {
                "available": True,
                "answer": _render_tool_results_plain(tr),
                "tools_used": ["simulate_what_if"],
                "results": tr,
                "state": _state_to_dict(_next_state_from_tools(sanitized_state, tr)),
            }

        if extracted_miss is not None and not matched_subj and not subj_candidates:
            # Default cleanly to overall when user replies concisely with just a number (e.g. "6 classes")
            sim_args = {"future_miss": extracted_miss, "future_attend": 0}
            out = _execute_readonly_tool("simulate_what_if", sim_args, minimized)
            tr = [{"tool": "simulate_what_if", "output": out}]
            return {
                "available": True,
                "answer": _render_tool_results_plain(tr),
                "tools_used": ["simulate_what_if"],
                "results": tr,
                "state": _state_to_dict(_next_state_from_tools(sanitized_state, tr)),
            }

        if sanitized_state.last_future_miss is not None and (wants_overall or matched_subj is not None):
            sim_args = {
                "future_miss": sanitized_state.last_future_miss,
                "future_attend": sanitized_state.last_future_attend or 0,
            }
            if matched_subj is not None:
                sim_args["subject"] = matched_subj.subject_code
            out = _execute_readonly_tool("simulate_what_if", sim_args, minimized)
            tr = [{"tool": "simulate_what_if", "output": out}]
            return {
                "available": True,
                "answer": _render_tool_results_plain(tr),
                "tools_used": ["simulate_what_if"],
                "results": tr,
                "state": _state_to_dict(_next_state_from_tools(sanitized_state, tr)),
            }

    if llm_provider is None:
        log_event(
            logger,
            logging.WARNING,
            "assistant_unavailable_no_provider",
            student_id=str(web_session.student_id),
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error_code": "ASSISTANT_UNAVAILABLE",
                "message": "The AI assistant is currently unavailable. Your dashboard and calculator still work normally.",
            },
        )

    # Attach compact non-identifying subject directory (code -> name only; zero counts or PII)
    prompt_sections = [_SYSTEM_PROMPT]
    if sanitized_state.pending_action or sanitized_state.last_subject_code or sanitized_state.last_future_miss is not None:
        slot_parts: list[str] = []
        if sanitized_state.pending_action:
            slot_parts.append(f"pending_action={sanitized_state.pending_action}")
        if sanitized_state.last_subject_code:
            slot_parts.append(f"last_subject_code={sanitized_state.last_subject_code}")
        if sanitized_state.last_future_miss is not None:
            slot_parts.append(f"last_future_miss={sanitized_state.last_future_miss}")
        if sanitized_state.last_future_attend is not None:
            slot_parts.append(f"last_future_attend={sanitized_state.last_future_attend}")
        if sanitized_state.last_target_percentage is not None:
            slot_parts.append(f"last_target_percentage={sanitized_state.last_target_percentage:g}")
        prompt_sections.append("Session state: " + ", ".join(slot_parts))
    if minimized.subjects:
        dir_lines = [
            f"- {s.subject_code}: {s.subject_name}" if s.subject_name != s.subject_code else f"- {s.subject_code}"
            for s in minimized.subjects
        ]
        prompt_sections.append("Subject directory (code: name):\n" + "\n".join(dir_lines))
    system_prompt = "\n\n".join(prompt_sections)

    messages: list[LLMMessage | dict[str, Any]] = [
        LLMMessage(role="system", content=system_prompt),
        LLMMessage(role="user", content=redact_secrets(body.question.strip())),
    ]
    tools_used: list[str] = []
    tool_results: list[dict[str, Any]] = []

    try:
        first_resp = await llm_provider.chat_completion(
            messages=messages,
            tools=READ_ONLY_ATTENDANCE_TOOLS,
            tool_choice="auto",
            temperature=0.1,
            max_tokens=400,
        )

        if not first_resp.tool_calls:
            raw_answer = (first_resp.content or "").strip() or (
                "I can help with your overall attendance, subject-wise summary, highest/lowest subjects, "
                "safe bunks, required classes, and what-if simulations."
            )
            # Calculation Integrity Guard (ported from legacy Beru): block ungrounded LLM % math.
            if contains_ungrounded_attendance_calculation(raw_answer):
                raw_answer = (
                    "To keep numbers exact, I only report attendance calculations computed by the backend. "
                    "Please ask with a specific subject or class count (for example, 'What if I miss 3 classes?')."
                )
            return {
                "available": True,
                "answer": raw_answer,
                "tools_used": [],
                "results": [],
                "state": _state_to_dict(sanitized_state),
            }

        selected_calls = list(first_resp.tool_calls[:_MAX_TOOL_CALLS_PER_TURN])
        for tc in selected_calls:
            safe_args = tc.arguments if isinstance(tc.arguments, dict) else {}
            result = _execute_readonly_tool(tc.name, safe_args, minimized)
            tools_used.append(tc.name)
            tool_results.append({"tool": tc.name, "output": result})

        # Deterministic plain-text rendering eliminates paraphrasing/rounding drift
        # AND cuts LLM requests/tokens in half (1 call per question instead of 2).
        answer = _render_tool_results_plain(tool_results) or (
            "Here are your deterministic attendance numbers from the latest snapshot."
        )
        updated_state = _next_state_from_tools(sanitized_state, tool_results)
        log_event(
            logger,
            logging.INFO,
            "assistant_ask_completed",
            student_id=str(web_session.student_id),
            tool_count=len(tools_used),
        )
        return {
            "available": True,
            "answer": answer,
            "tools_used": tools_used,
            "results": tool_results,
            "state": _state_to_dict(updated_state),
        }
    except HTTPException:
        raise
    except Exception as exc:
        log_event(
            logger,
            logging.WARNING,
            "assistant_provider_error",
            student_id=str(web_session.student_id),
            error_type=type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error_code": "ASSISTANT_UNAVAILABLE",
                "message": "The AI assistant is temporarily unavailable. Your dashboard and calculator still work normally.",
            },
        ) from None
