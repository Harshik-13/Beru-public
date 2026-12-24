"""
Portal sync service.

Orchestrates the complete flow of syncing attendance data from the
Doctus portal into Beru's attendance domain.
"""

import asyncio
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.integrations.portal.credential_store import (
    CredentialDecryptionError,
    FernetCredentialConfig,
    FernetCredentialStore,
)
from app.integrations.portal.sync_lease import (
    PortalSyncLease,
    PortalSyncLeaseLostError,
    acquire_sync_lease,
    lease_renewal_heartbeat,
    release_sync_lease,
    verify_sync_lease,
)
from app.integrations.portal.doctus import (
    DoctusAdapter,
    DoctusAdapterError,
    DoctusLoginError,
    DoctusSessionError,
)
from app.models.attendance import AttendanceProvenance
from app.models.portal_credential import PortalCredentialStatus

logger = logging.getLogger(__name__)

_held_sync_locks: ContextVar[dict[UUID, PortalSyncLease]] = ContextVar(
    "_held_sync_locks", default={}
)

if TYPE_CHECKING:
    from app.integrations.portal.dto import PortalAttendance
    from app.models.attendance import AttendanceSnapshot, SubjectAttendance
    from app.repositories.attendance import (
        AttendanceSnapshotRepository,
        SubjectAttendanceRepository,
    )
    from app.repositories.portal_credential import PortalCredentialRepository
    from app.repositories.timetable import TimetableRepository
else:
    from app.models.attendance import AttendanceSnapshot, SubjectAttendance
    from app.repositories.attendance import (
        AttendanceSnapshotRepository,
        SubjectAttendanceRepository,
    )
    from app.repositories.portal_credential import PortalCredentialRepository
    from app.repositories.timetable import TimetableRepository


class PortalSyncError(Exception):
    """Base exception for portal sync errors."""

    pass


class PortalSyncConflictError(PortalSyncError):
    """Raised when another worker already holds the per-student sync lease."""


class PortalCredentialsMissingError(PortalSyncError):
    """Raised when portal credentials are not configured for the student."""

    pass


class PortalLoginError(PortalSyncError):
    """Raised when portal login fails."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class PortalSessionError(PortalSyncError):
    """Raised when portal session is invalid or expired."""

    pass


class SemesterNotFoundError(PortalSyncError):
    """Raised when semester cannot be determined."""

    pass


@dataclass(frozen=True, slots=True)
class PortalSyncResult:
    """Result of a portal sync operation."""

    success: bool
    snapshot_id: str | None = None
    captured_at: str | None = None
    overall_percentage: float | None = None
    subject_count: int = 0
    message: str | None = None


@dataclass(frozen=True, slots=True)
class PortalSyncConfig:
    """Configuration for portal sync."""

    portal_base_url: str = "https://portal.example.edu"
    portal_name: str = "doctus"


class PortalSyncService:
    """
    Service for syncing attendance data from the Doctus portal.

    Orchestrates:
    - Credential retrieval and decryption
    - Portal authentication
    - Semester selection
    - Attendance data retrieval and parsing
    - Persistence as verified attendance snapshots
    """

    def __init__(
        self,
        session: AsyncSession,
        config: PortalSyncConfig | None = None,
    ):
        self.session = session
        self.config = config or PortalSyncConfig()
        self._credential_store: FernetCredentialStore | None = None
        self._credential_repo: PortalCredentialRepository | None = None
        self._snapshot_repo: AttendanceSnapshotRepository | None = None
        self._subject_repo: SubjectAttendanceRepository | None = None
        self._timetable_repo: TimetableRepository | None = None

    @property
    def credential_store(self) -> FernetCredentialStore:
        if self._credential_store is None:
            from app.core.config import settings

            config = FernetCredentialConfig.from_settings(
                settings.portal_credential_encryption_key
            )
            self._credential_store = FernetCredentialStore(self.session, config)
        return self._credential_store

    @property
    def credential_repo(self) -> "PortalCredentialRepository":
        if self._credential_repo is None:
            self._credential_repo = PortalCredentialRepository(self.session)
        return self._credential_repo

    @property
    def snapshot_repo(self) -> AttendanceSnapshotRepository:
        if self._snapshot_repo is None:
            self._snapshot_repo = AttendanceSnapshotRepository(self.session)
        return self._snapshot_repo

    @property
    def subject_repo(self) -> SubjectAttendanceRepository:
        if self._subject_repo is None:
            self._subject_repo = SubjectAttendanceRepository(self.session)
        return self._subject_repo

    @property
    def timetable_repo(self) -> TimetableRepository:
        if self._timetable_repo is None:
            self._timetable_repo = TimetableRepository(self.session)
        return self._timetable_repo

    FRESHNESS_TTL = timedelta(hours=4)

    def is_snapshot_fresh(self, snapshot: AttendanceSnapshot | None) -> bool:
        """Check if an attendance snapshot is less than 4 hours old."""
        if not snapshot or not snapshot.captured_at:
            return False
        age = datetime.now(UTC) - snapshot.captured_at
        return age < self.FRESHNESS_TTL

    async def get_or_sync_attendance(
        self,
        student_id: UUID,
        force_sync: bool = False,
        semester_id: str | None = None,
    ) -> tuple[AttendanceSnapshot | None, AttendanceProvenance, str | None]:
        """
        Retrieve fresh attendance data for a student, syncing from Doctus if stale.

        Enforces:
        - 4-hour freshness TTL
        - Async keyed locking to prevent concurrent duplicate syncs
        - Graceful fallback to cached snapshot if live sync fails
        - Zero fabrication if no data is available
        """
        # 1. Fast-path check without acquiring lock
        latest_snapshot = await self.snapshot_repo.get_latest_for_student_with_subjects(student_id)
        if not force_sync and self.is_snapshot_fresh(latest_snapshot):
            return latest_snapshot, AttendanceProvenance.PORTAL_SNAPSHOT_FRESH, None

        # 2. Acquire PostgreSQL-backed per-student lease to prevent thundering herd
        lease = await acquire_sync_lease(self.session, student_id)
        if lease is None:
            return (
                latest_snapshot,
                AttendanceProvenance.PORTAL_SNAPSHOT_STALE,
                "Attendance sync is already in progress. Showing cached snapshot.",
            )
        held = dict(_held_sync_locks.get())
        held[student_id] = lease
        token = _held_sync_locks.set(held)
        release_err: str | None = None
        clear_err = False
        try:
            # Re-check under lease
            latest_snapshot = await self.snapshot_repo.get_latest_for_student_with_subjects(student_id)
            if not force_sync and self.is_snapshot_fresh(latest_snapshot):
                return latest_snapshot, AttendanceProvenance.PORTAL_SNAPSHOT_FRESH, None

            # Verify credentials exist
            credential = await self.credential_repo.get_by_student_and_portal(student_id, "doctus")
            if not credential:
                if latest_snapshot:
                    return (
                        latest_snapshot,
                        AttendanceProvenance.PORTAL_SNAPSHOT_STALE,
                        "No portal credentials configured. Showing cached snapshot.",
                    )
                return (
                    None,
                    AttendanceProvenance.PORTAL_SNAPSHOT_STALE,
                    "No portal credentials configured. Please connect your college portal.",
                )

            if credential.status == PortalCredentialStatus.RECONNECT_REQUIRED:
                if latest_snapshot:
                    return (
                        latest_snapshot,
                        AttendanceProvenance.PORTAL_SNAPSHOT_STALE,
                        "Portal credentials require reconnection. Showing cached snapshot.",
                    )
                return (
                    None,
                    AttendanceProvenance.PORTAL_SNAPSHOT_STALE,
                    "Portal credentials require reconnection. Please connect your college portal.",
                )

            try:
                await self.sync_attendance(student_id, semester_id)
                clear_err = True
                refreshed = await self.snapshot_repo.get_latest_for_student_with_subjects(student_id)
                return refreshed, AttendanceProvenance.PORTAL_LIVE_SYNC, None
            except (DoctusLoginError, PortalLoginError) as e:
                is_cred_rej = getattr(e, "is_credential_rejection", False) or isinstance(e, PortalLoginError)
                if is_cred_rej:
                    release_err = "INVALID_CREDENTIALS"
                    logger.warning(
                        "portal_sync_auth_failed student_id=%s",
                        student_id,
                    )
                    if latest_snapshot:
                        return (
                            latest_snapshot,
                            AttendanceProvenance.PORTAL_SNAPSHOT_STALE,
                            "Portal login failed. Please reconnect credentials.",
                        )
                    return (
                        None,
                        AttendanceProvenance.PORTAL_SNAPSHOT_STALE,
                        "Portal login failed. Please reconnect credentials.",
                    )
                release_err = "PORTAL_UNAVAILABLE"
                logger.warning(
                    "portal_sync_transient_error student_id=%s",
                    student_id,
                )
                user_msg = "Live portal refresh temporarily unavailable."
                if latest_snapshot:
                    return (
                        latest_snapshot,
                        AttendanceProvenance.PORTAL_SNAPSHOT_STALE,
                        user_msg,
                    )
                return (
                    None,
                    AttendanceProvenance.PORTAL_SNAPSHOT_STALE,
                    user_msg,
                )
            except Exception as e:
                release_err = "SYNC_FAILED"
                logger.warning("portal_sync_failed student_id=%s", student_id)
                if "redirect" in str(e).lower():
                    user_msg = "College portal session was redirected; checking authentication."
                else:
                    user_msg = "Live portal refresh unavailable."
                if latest_snapshot:
                    return (
                        latest_snapshot,
                        AttendanceProvenance.PORTAL_SNAPSHOT_STALE,
                        user_msg,
                    )
                return (
                    None,
                    AttendanceProvenance.PORTAL_SNAPSHOT_STALE,
                    user_msg,
                )
        except asyncio.CancelledError:
            release_err = "SYNC_CANCELLED"
            raise
        finally:
            _held_sync_locks.reset(token)
            try:
                async with async_session_factory() as cleanup_db:
                    await release_sync_lease(
                        cleanup_db,
                        lease,
                        error_code=release_err,
                        clear_error=clear_err,
                    )
            except Exception:
                logger.warning("portal_sync_lease_release_failed student_id=%s", student_id)

    async def sync_attendance(
        self,
        student_id: UUID,
        semester_id: str | None = None,
    ) -> "PortalSyncResult":
        """Sync attendance data under a PostgreSQL-backed fenced per-student lease."""
        existing_lease = _held_sync_locks.get().get(student_id)
        if existing_lease is not None:
            return await self._sync_attendance_unlocked(
                student_id, semester_id, lease=existing_lease
            )

        lease = await acquire_sync_lease(self.session, student_id)
        if lease is None:
            raise PortalSyncConflictError("Attendance sync already in progress.")

        held = dict(_held_sync_locks.get())
        held[student_id] = lease
        token = _held_sync_locks.set(held)
        release_err: str | None = None
        clear_err = False
        try:
            async with lease_renewal_heartbeat(async_session_factory, lease):
                result = await self._sync_attendance_unlocked(
                    student_id, semester_id, lease=lease
                )
            clear_err = True
            return result
        except PortalLoginError:
            release_err = "INVALID_CREDENTIALS"
            raise
        except PortalSyncLeaseLostError:
            release_err = "LEASE_LOST"
            raise
        except PortalSyncError:
            release_err = "PORTAL_UNAVAILABLE"
            raise
        except asyncio.CancelledError:
            release_err = "SYNC_CANCELLED"
            raise
        except Exception:
            release_err = "SYNC_FAILED"
            raise
        finally:
            _held_sync_locks.reset(token)
            try:
                async with async_session_factory() as cleanup_db:
                    await release_sync_lease(
                        cleanup_db,
                        lease,
                        error_code=release_err,
                        clear_error=clear_err,
                    )
            except Exception:
                logger.warning("portal_sync_lease_release_failed student_id=%s", student_id)

    async def sync_attendance_with_session(
        self,
        student_id: UUID,
        adapter: DoctusAdapter,
        semester_id: str | None = None,
        lease: PortalSyncLease | None = None,
    ) -> "PortalSyncResult":
        """Fetch and persist attendance using an already-authenticated DoctusAdapter.

        When `lease` is provided, ownership and fencing generation are verified
        inside the persistence transaction before committing any attendance snapshot.
        """
        try:
            attendance, _semesters = await adapter.get_attendance_and_semesters(
                target_semester_id=semester_id
            )
        except DoctusSessionError as e:
            raise PortalSyncError("Portal session error") from e
        except DoctusAdapterError as e:
            raise PortalSyncError("Attendance fetch failed") from e

        if lease is not None:
            still_owned = await verify_sync_lease(self.session, lease, commit=False)
            if not still_owned:
                await self.session.rollback()
                raise PortalSyncLeaseLostError(
                    "Sync lease lost before snapshot commit; refusing stale write."
                )

        snapshot = await self._persist_attendance(
            student_id=student_id,
            attendance=attendance,
            semester_id=attendance.semester_id,
        )
        now = datetime.now(UTC)
        await self.credential_repo.update_sync_timestamp(student_id, "doctus", now)
        await self.credential_repo.update_status(
            student_id,
            "doctus",
            PortalCredentialStatus.CONNECTED,
        )
        snapshot_id_str = str(snapshot.id)
        captured_at_str = (
            snapshot.captured_at.isoformat()
            if snapshot.captured_at
            else now.isoformat()
        )
        overall_pct_val = snapshot.overall_percentage()
        subject_cnt_val = len(attendance.subjects)
        await self.session.commit()
        return PortalSyncResult(
            success=True,
            snapshot_id=snapshot_id_str,
            captured_at=captured_at_str,
            overall_percentage=overall_pct_val,
            subject_count=subject_cnt_val,
            message="Attendance synced successfully",
        )

    async def _sync_attendance_unlocked(
        self,
        student_id: UUID,
        semester_id: str | None = None,
        *,
        lease: PortalSyncLease | None = None,
    ) -> "PortalSyncResult":
        """Sync attendance data (caller must hold the per-student sync lease)."""
        # Step 1: Retrieve and decrypt portal credentials
        credential = await self.credential_repo.get_by_student_and_portal(
            student_id, "doctus"
        )
        if not credential:
            raise PortalCredentialsMissingError(
                "No portal credentials configured."
            )

        try:
            cred_tuple = await self.credential_store.get_credential(
                student_id, "doctus"
            )
        except CredentialDecryptionError as e:
            await self.credential_repo.update_status(
                student_id,
                credential.portal,
                PortalCredentialStatus.RECONNECT_REQUIRED,
                last_auth_failure_at=datetime.now(UTC),
            )
            await self.session.commit()
            raise PortalLoginError("Portal credentials require reconnection.") from e

        if not cred_tuple or not credential.roll_number or not cred_tuple[1]:
            raise PortalCredentialsMissingError(
                "Portal credentials not configured correctly."
            )
        portal_name = credential.portal
        roll_number = credential.roll_number
        password = cred_tuple[1]

        # Close read transaction before external Doctus HTTP calls
        await self.session.commit()

        # Step 2: Create Doctus adapter and authenticate
        async with DoctusAdapter() as adapter:
            try:
                await adapter.login(roll_number, password)
            except DoctusLoginError as e:
                if getattr(e, "is_credential_rejection", False):
                    await self.credential_repo.update_status(
                        student_id,
                        portal_name,
                        PortalCredentialStatus.RECONNECT_REQUIRED,
                        last_auth_failure_at=datetime.now(UTC),
                    )
                    await self.session.commit()
                    raise PortalLoginError(
                        "Portal login failed.", status_code=e.status_code
                    ) from e
                logger.warning(
                    "portal_login_transient_error student_id=%s",
                    student_id,
                )
                raise PortalSyncError("College portal temporarily unavailable.") from e
            except DoctusAdapterError as e:
                raise PortalSyncError("Portal communication error.") from e

            # Step 3 & 4: Fetch attendance and persist snapshot (fenced by lease)
            return await self.sync_attendance_with_session(
                student_id, adapter, semester_id=semester_id, lease=lease
            )

    async def _persist_attendance(
        self,
        student_id: UUID,
        attendance: "PortalAttendance",
        semester_id: str,
    ):
        """
        Persist attendance data as a new snapshot with subject records.

        This creates an immutable snapshot that preserves the exact
        state of attendance at the time of sync.
        """
        # Create the snapshot
        snapshot = AttendanceSnapshot(
            student_id=student_id,
            source="doctus",
            captured_at=datetime.now(UTC),
            semester_id=attendance.semester_id or semester_id,
            overall_attended=attendance.overall_attended,
            overall_conducted=attendance.overall_conducted,
        )
        await self.snapshot_repo.create(snapshot)

        # Create subject attendance records
        subject_records = []
        for subject in attendance.subjects:
            subject_record = SubjectAttendance(
                snapshot_id=snapshot.id,
                subject_code=subject.subject_code,
                subject_name=subject.subject_name,
                monthly_period=subject.monthly_period,
                monthly_attended=subject.monthly_attended,
                monthly_conducted=subject.monthly_conducted,
                cumulative_attended=subject.cumulative_attended,
                cumulative_conducted=subject.cumulative_conducted,
            )
            subject_records.append(subject_record)

        if subject_records:
            await self.subject_repo.create_batch(subject_records)

        # Refresh to load subjects relationship
        await self.session.refresh(snapshot)
        return snapshot


def create_portal_sync_service(session: AsyncSession) -> PortalSyncService:
    """Factory function to create a portal sync service."""
    return PortalSyncService(session)
