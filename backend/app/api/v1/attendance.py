"""V1 Attendance dashboard, subjects, target, and deterministic calculator endpoints.

All endpoints:
- Enforce server-side `require_web_session` (strictly scoped to `web_session.student_id`).
- Read cached snapshots ONLY (`auto_sync=False`) — never trigger hidden Doctus logins.
- Perform exact unrounded `Decimal` comparisons; round only for display.
- Core dashboard/subjects/calculator endpoints have zero LLM or timetable dependency;
  only the optional user-triggered `suggest-names` endpoint invokes the LLM (bare codes only).
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.portal import _compute_portal_state
from app.core.config import settings
from app.core.structured_logging import log_event
from app.integrations.portal.subject_catalog import (
    lookup_catalog_name,
    resolve_subject_display_name,
)
from app.integrations.portal.sync_lease import get_sync_state
from app.intelligence.providers import LLMMessage, create_llm_provider
from app.intelligence.services.attendance_service import (
    AttendanceService,
    calculate_percentage,
    calculate_recovery,
    exact_is_below_target,
    exact_safe_bunks,
    round_percentage,
    simulate_absence,
)
from app.repositories.portal_credential import PortalCredentialRepository
from app.repositories.student import StudentRepository
from app.repositories.subject_alias import SubjectAliasRepository
from app.security.persistent_rate_limit import (
    check_persistent_limit,
    student_bucket_key,
)
from app.security.web_auth import (
    AuthenticatedWebSession,
    get_db,
    require_csrf,
    require_web_session,
)

logger = logging.getLogger("beru.attendance")
router = APIRouter(prefix="/api/v1/attendance", tags=["attendance"])

SUGGEST_NAMES_RATE_LIMIT_MAX_REQUESTS = 5
SUGGEST_NAMES_RATE_LIMIT_WINDOW_SECONDS = 60
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_MD_STRIP_RE = re.compile(r"[`*_#]+")


class CalculateRequest(BaseModel):
    mode: Literal["bunk", "recovery", "what_if"]
    subject_code: str | None = Field(default=None, max_length=30)
    attended: int | None = Field(default=None, ge=0, le=100000)
    conducted: int | None = Field(default=None, ge=0, le=100000)
    target_percentage: float | None = Field(default=None, ge=1.0, le=100.0)
    future_attend: int = Field(default=0, ge=0, le=1000)
    future_miss: int = Field(default=0, ge=0, le=1000)


class TargetUpdateRequest(BaseModel):
    target_percentage: float = Field(ge=1.0, le=100.0)


class SubjectAliasRequest(BaseModel):
    display_name: str = Field(min_length=2, max_length=100)

    @field_validator("display_name")
    @classmethod
    def _clean_display_name(cls, value: str) -> str:
        cleaned = _CTRL_CHARS_RE.sub("", value).strip()
        if len(cleaned) < 2:
            raise ValueError("display_name must be at least 2 printable characters")
        if len(cleaned) > 100:
            raise ValueError("display_name must be at most 100 characters")
        return cleaned


def _sanitize_suggested_name(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = _CTRL_CHARS_RE.sub(" ", raw)
    cleaned = _MD_STRIP_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" \"'.,:-")
    if len(cleaned) < 2:
        return None
    return cleaned[:100]


def _target_status(attended: int, conducted: int, target: float) -> str:
    if conducted <= 0:
        return "unavailable"
    if exact_is_below_target(attended, conducted, target):
        return "below"
    # Compare exact unrounded ratio against target (cross-multiplied to avoid float/rounding loss).
    if Decimal(attended) * Decimal(100) > Decimal(str(target)) * Decimal(conducted):
        return "above"
    return "at_target"


async def _get_target(db: AsyncSession, student_id: Any) -> float:
    student_repo = StudentRepository(db)
    student = await student_repo.get_by_id(student_id)
    if student and student.attendance_target is not None:
        return float(student.attendance_target)
    return 75.0


def _subject_payload(
    subject: Any,
    target: float,
    aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    att = int(subject.cumulative_attended)
    cond = int(subject.cumulative_conducted)
    raw_pct = calculate_percentage(att, cond)
    pct = round_percentage(raw_pct)
    st = _target_status(att, cond, target)
    if cond == 0:
        safe_bunks = 0
        classes_needed: int | None = None
        achievable = True
    elif st == "below":
        safe_bunks = 0
        rec = calculate_recovery(att, cond, target)
        classes_needed = rec.classes_needed
        achievable = rec.achievable
    else:
        safe_bunks = exact_safe_bunks(att, cond, target)
        classes_needed = 0
        achievable = True

    display_name, name_source = resolve_subject_display_name(
        subject.subject_code,
        subject.subject_name,
        aliases=aliases,
    )
    monthly_pct = (
        round_percentage(subject.monthly_percentage())
        if subject.monthly_percentage() is not None
        else None
    )
    return {
        "subject_code": subject.subject_code,
        "subject_name": display_name,
        "name_source": name_source,
        "attended": att,
        "conducted": cond,
        "percentage": pct,
        "target_percentage": target,
        "difference": round(pct - target, 2) if cond > 0 else 0.0,
        "status": st,
        "safe_bunks": safe_bunks,
        "classes_needed": classes_needed,
        "achievable": achievable,
        "monthly_period": subject.monthly_period,
        "monthly_attended": subject.monthly_attended,
        "monthly_conducted": subject.monthly_conducted,
        "monthly_percentage": monthly_pct,
    }


@router.get("/dashboard")
async def get_dashboard(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_web_session)],
) -> dict[str, Any]:
    """Return cached attendance dashboard summary (never triggers Doctus login)."""
    response.headers["Cache-Control"] = "no-store"
    cred_repo = PortalCredentialRepository(db)
    credential = await cred_repo.get_by_student_and_portal(
        web_session.student_id, "doctus"
    )
    is_syncing, last_err = await get_sync_state(db, web_session.student_id)
    sync_state, is_stale, last_sync, trust, err_code = _compute_portal_state(
        is_syncing=is_syncing,
        last_err=last_err,
        credential=credential,
    )

    target = await _get_target(db, web_session.student_id)
    att_svc = AttendanceService(db)
    snapshot = await att_svc.get_latest_snapshot(
        str(web_session.student_id), auto_sync=False
    )

    if snapshot is None:
        return {
            "available": False,
            "target_percentage": target,
            "overall": None,
            "subjects": [],
            "sync": {
                "state": sync_state,
                "last_successful_sync_at": last_sync,
                "is_stale": is_stale,
                "binding_trust_level": trust,
                "last_error_code": err_code,
            },
        }

    overall_att, overall_cond, overall_pct, legacy_reconciled, diff, _st, gap = (
        att_svc._reconcile_snapshot_overall(snapshot, target)
    )
    overall_status = _target_status(overall_att, overall_cond, target)
    if overall_cond == 0:
        safe_bunks = 0
        classes_needed: int | None = None
        achievable = True
    elif overall_status == "below":
        safe_bunks = 0
        rec = calculate_recovery(overall_att, overall_cond, target)
        classes_needed = rec.classes_needed
        achievable = rec.achievable
    else:
        safe_bunks = exact_safe_bunks(overall_att, overall_cond, target)
        classes_needed = 0
        achievable = True

    aliases = await SubjectAliasRepository(db).list_for_student(web_session.student_id)
    subjects = [_subject_payload(s, target, aliases=aliases) for s in snapshot.subjects]
    # Surface subjects needing attention first, then lowest percentage
    priority = {"below": 0, "at_target": 1, "above": 2, "unavailable": 3}
    subjects.sort(key=lambda s: (priority.get(s["status"], 4), s["percentage"]))

    captured_at = snapshot.captured_at
    if captured_at and captured_at.tzinfo is None:
        captured_at = captured_at.replace(tzinfo=UTC)
    snapshot_stale = (
        (datetime.now(UTC) - captured_at) > timedelta(hours=settings.attendance_stale_after_hours)
        if captured_at
        else True
    )

    return {
        "available": True,
        "target_percentage": target,
        "overall": {
            "attended": overall_att,
            "conducted": overall_cond,
            "percentage": overall_pct,
            "target_percentage": target,
            "difference": diff,
            "gap_percentage": gap,
            "status": overall_status,
            "safe_bunks": safe_bunks,
            "classes_needed": classes_needed,
            "achievable": achievable,
            "captured_at": captured_at.isoformat() if captured_at else None,
            "semester_id": snapshot.semester_id,
            "legacy_snapshot_reconciled": legacy_reconciled,
        },
        "subjects": subjects,
        "sync": {
            "state": sync_state,
            "last_successful_sync_at": last_sync or (captured_at.isoformat() if captured_at else None),
            "is_stale": is_stale or snapshot_stale,
            "binding_trust_level": trust,
            "last_error_code": err_code,
        },
    }


@router.get("/subjects/{subject_code}")
async def get_subject_detail(
    subject_code: str,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_web_session)],
) -> dict[str, Any]:
    """Return detailed attendance metrics for one subject (cached snapshot only)."""
    response.headers["Cache-Control"] = "no-store"
    target = await _get_target(db, web_session.student_id)
    att_svc = AttendanceService(db)
    snapshot = await att_svc.get_latest_snapshot(
        str(web_session.student_id), auto_sync=False
    )
    if snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error_code": "ATTENDANCE_UNAVAILABLE"},
        )

    code_norm = subject_code.strip().casefold()
    matched = next(
        (s for s in snapshot.subjects if s.subject_code.strip().casefold() == code_norm),
        None,
    )
    if matched is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error_code": "SUBJECT_NOT_FOUND"},
        )

    aliases = await SubjectAliasRepository(db).list_for_student(web_session.student_id)
    return _subject_payload(matched, target, aliases=aliases)


@router.put("/subjects/{subject_code}/alias")
async def save_subject_alias(
    subject_code: str,
    payload: SubjectAliasRequest,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_csrf)],
) -> dict[str, Any]:
    """Save or update a student-confirmed display name for a subject code."""
    response.headers["Cache-Control"] = "no-store"
    att_svc = AttendanceService(db)
    snapshot = await att_svc.get_latest_snapshot(
        str(web_session.student_id), auto_sync=False
    )
    if snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error_code": "ATTENDANCE_UNAVAILABLE"},
        )

    code_norm = subject_code.strip().casefold()
    matched = next(
        (s for s in snapshot.subjects if s.subject_code.strip().casefold() == code_norm),
        None,
    )
    if matched is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error_code": "SUBJECT_NOT_FOUND"},
        )

    canonical_code = str(matched.subject_code).strip().upper()
    alias_repo = SubjectAliasRepository(db)
    saved = await alias_repo.upsert(
        web_session.student_id,
        canonical_code,
        payload.display_name,
        source="user_confirmed",
    )
    await db.commit()
    return {
        "subject_code": canonical_code,
        "subject_name": saved.display_name,
        "name_source": "confirmed",
    }


@router.post("/subjects/suggest-names")
async def suggest_subject_names(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_csrf)],
) -> dict[str, Any]:
    """Suggest candidate display names for unresolved subject codes.

    Security & privacy guarantees:
    - Never persists suggestions; user must explicitly confirm via PUT /subjects/{code}/alias.
    - Sends ONLY bare subject codes to the LLM (zero roll number, email, student_id, or counts).
    - Commits read transaction before any external LLM call.
    - Degrades gracefully if the LLM provider is unavailable.
    """
    response.headers["Cache-Control"] = "no-store"
    await check_persistent_limit(
        db,
        bucket_key=student_bucket_key("suggest_names", web_session.student_id),
        max_requests=SUGGEST_NAMES_RATE_LIMIT_MAX_REQUESTS,
        window_seconds=SUGGEST_NAMES_RATE_LIMIT_WINDOW_SECONDS,
        fail_closed_code="SUGGEST_UNAVAILABLE",
    )

    att_svc = AttendanceService(db)
    snapshot = await att_svc.get_latest_snapshot(
        str(web_session.student_id), auto_sync=False
    )
    if snapshot is None:
        await db.commit()
        return {"suggestions": [], "llm_available": True}

    aliases = await SubjectAliasRepository(db).list_for_student(web_session.student_id)
    unresolved_codes: list[str] = []
    seen: set[str] = set()
    for s in snapshot.subjects:
        code_upper = str(s.subject_code).strip().upper()
        if not code_upper or code_upper in seen:
            continue
        seen.add(code_upper)
        _name, source = resolve_subject_display_name(
            s.subject_code,
            s.subject_name,
            aliases=aliases,
        )
        if source == "code":
            unresolved_codes.append(code_upper)

    await db.commit()

    if not unresolved_codes:
        return {"suggestions": [], "llm_available": True}

    suggestions: list[dict[str, str]] = []
    need_llm: list[str] = []
    for code in unresolved_codes:
        cat_name = lookup_catalog_name(code)
        if cat_name:
            suggestions.append(
                {
                    "subject_code": code,
                    "suggested_name": cat_name,
                    "source": "catalog",
                }
            )
        else:
            need_llm.append(code)

    if not need_llm:
        return {"suggestions": suggestions, "llm_available": True}

    provider = None
    llm_available = True
    try:
        provider = await create_llm_provider()
        if provider is None:
            return {"suggestions": suggestions, "llm_available": False}

        prompt = (
            "Map these VNR VJIET engineering course codes to their most likely full subject names.\n"
            "Return ONLY a JSON object where keys are the exact input codes and values are short full subject names.\n"
            "Do not invent extra codes. If unsure about a code, omit it from the JSON.\n"
            f"Codes: {json.dumps(need_llm)}"
        )
        resp = await provider.chat_completion(
            messages=[
                LLMMessage(
                    role="system",
                    content="You return strict JSON mapping college course codes to full subject names.",
                ),
                LLMMessage(role="user", content=prompt),
            ],
            temperature=0.0,
            max_tokens=300,
        )
        raw_content = (resp.content or "").strip()
        # Extract JSON object if wrapped in fences
        start_idx = raw_content.find("{")
        end_idx = raw_content.rfind("}")
        parsed: Any = {}
        if start_idx != -1 and end_idx > start_idx:
            parsed = json.loads(raw_content[start_idx : end_idx + 1])

        allowed_codes = set(need_llm)
        if isinstance(parsed, dict):
            for k, v in parsed.items():
                if not isinstance(k, str):
                    continue
                code_upper = k.strip().upper()
                if code_upper not in allowed_codes:
                    continue
                clean_name = _sanitize_suggested_name(v)
                if clean_name and clean_name.upper() != code_upper:
                    suggestions.append(
                        {
                            "subject_code": code_upper,
                            "suggested_name": clean_name,
                            "source": "llm_unverified",
                        }
                    )
    except Exception:
        llm_available = False
        log_event(
            logger,
            logging.WARNING,
            "subject_name_suggest_failed",
            student_id=str(web_session.student_id),
        )
    finally:
        if provider is not None:
            try:
                await provider.close()
            except Exception:
                pass

    return {"suggestions": suggestions, "llm_available": llm_available}


@router.post("/calculate")
async def calculate_attendance(
    payload: CalculateRequest,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_web_session)],
) -> dict[str, Any]:
    """Run pure deterministic attendance calculation (zero LLM, zero timetable, zero DB write)."""
    response.headers["Cache-Control"] = "no-store"
    default_target = await _get_target(db, web_session.student_id)
    target = payload.target_percentage if payload.target_percentage is not None else default_target
    label = "Overall"

    if payload.attended is not None and payload.conducted is not None:
        if payload.attended > payload.conducted:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"error_code": "ATTENDED_EXCEEDS_CONDUCTED"},
            )
        att, cond = payload.attended, payload.conducted
        label = "Custom"
    else:
        att_svc = AttendanceService(db)
        snapshot = await att_svc.get_latest_snapshot(
            str(web_session.student_id), auto_sync=False
        )
        if snapshot is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error_code": "ATTENDANCE_UNAVAILABLE"},
            )
        if payload.subject_code:
            code_norm = payload.subject_code.strip().casefold()
            matched = next(
                (
                    s
                    for s in snapshot.subjects
                    if s.subject_code.strip().casefold() == code_norm
                ),
                None,
            )
            if matched is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"error_code": "SUBJECT_NOT_FOUND"},
                )
            att, cond = int(matched.cumulative_attended), int(matched.cumulative_conducted)
            aliases = await SubjectAliasRepository(db).list_for_student(
                web_session.student_id
            )
            label, _src = resolve_subject_display_name(
                matched.subject_code,
                matched.subject_name,
                aliases=aliases,
            )
        else:
            att, cond, *_ = att_svc._reconcile_snapshot_overall(snapshot, target)

    curr_pct = round_percentage(calculate_percentage(att, cond))
    curr_status = _target_status(att, cond, target)

    if payload.mode == "bunk":
        safe_bunks = 0 if (cond == 0 or curr_status == "below") else exact_safe_bunks(att, cond, target)
        proj_pct = round_percentage(calculate_percentage(att, cond + safe_bunks)) if cond > 0 else 0.0
        return {
            "mode": "bunk",
            "label": label,
            "attended": att,
            "conducted": cond,
            "current_percentage": curr_pct,
            "target_percentage": target,
            "status": curr_status,
            "safe_bunks": safe_bunks,
            "projected_percentage": proj_pct,
        }

    if payload.mode == "recovery":
        rec = calculate_recovery(att, cond, target)
        return {
            "mode": "recovery",
            "label": label,
            "attended": att,
            "conducted": cond,
            "current_percentage": curr_pct,
            "target_percentage": target,
            "status": curr_status,
            "classes_needed": rec.classes_needed,
            "achievable": rec.achievable,
            "projected_percentage": rec.projected_percentage,
            "projected_attended": rec.projected_attended,
            "projected_conducted": rec.projected_conducted,
        }

    # What-if mode
    future_total = payload.future_attend + payload.future_miss
    sim = simulate_absence(att, cond, future_total, payload.future_miss)
    proj_status = _target_status(sim.projected_attended, sim.projected_conducted, target)
    return {
        "mode": "what_if",
        "label": label,
        "attended": att,
        "conducted": cond,
        "current_percentage": sim.current_percentage,
        "target_percentage": target,
        "future_attend": payload.future_attend,
        "future_miss": payload.future_miss,
        "projected_attended": sim.projected_attended,
        "projected_conducted": sim.projected_conducted,
        "projected_percentage": sim.projected_percentage,
        "delta": round(sim.projected_percentage - sim.current_percentage, 2),
        "status": proj_status,
    }


@router.put("/target")
async def update_attendance_target(
    payload: TargetUpdateRequest,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    web_session: Annotated[AuthenticatedWebSession, Depends(require_csrf)],
) -> dict[str, Any]:
    """Update authenticated student's target attendance percentage."""
    response.headers["Cache-Control"] = "no-store"
    att_svc = AttendanceService(db)
    await att_svc.set_attendance_target(
        str(web_session.student_id), payload.target_percentage
    )
    return {"target_percentage": payload.target_percentage, "ok": True}
