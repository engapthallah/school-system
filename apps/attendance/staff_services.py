import datetime
from typing import Optional, List, Dict, Tuple, Any
from django.conf import settings
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction, IntegrityError, models
from django.utils import timezone

from apps.accounts.permissions import RoleCode
from apps.academics.models import Shift
from apps.attendance.models import (
    SchoolClosure,
    StaffSessionStatus,
    StaffAttendanceSession,
    StaffAttendanceRecord,
    StaffAttendanceCorrection,
    StaffAttendanceStatus,
)
from apps.attendance.staff_selectors import expected_staff
from apps.core.clock import get_today
from apps.core.services import record_audit_event
from apps.staff.models import StaffMember, StaffStatus
from apps.timetable.models import TeachingDay


def check_can_manage_staff_attendance(actor) -> bool:
    """Ensure actor is authenticated and holds ADMIN or HEAD_TEACHER role."""
    if not actor or not actor.is_authenticated:
        raise PermissionDenied("Authentication required to manage staff attendance.")
    if actor.is_superuser:
        return True
    roles = set(actor.roles.values_list('code', flat=True))
    if RoleCode.ADMIN in roles or RoleCode.HEAD_TEACHER in roles:
        return True
    raise PermissionDenied("Only System Administrator and Head Teacher can manage staff attendance.")


def check_not_self_record(actor, staff: StaffMember, action: str = "mark") -> None:
    """Enforce Section 2.7: Nobody may mark or correct their own staff record."""
    if not actor or not actor.is_authenticated:
        return
    if getattr(staff, 'user_id', None) == actor.id:
        raise PermissionDenied(f"You cannot {action} your own attendance record.")
    actor_staff = getattr(actor, 'staff_member', None)
    if actor_staff and actor_staff.id == staff.id:
        raise PermissionDenied(f"You cannot {action} your own attendance record.")


def compute_staff_session_counts(session: StaffAttendanceSession) -> Dict[str, int]:
    """Recomputes counts from attendance records for a staff session."""
    records = StaffAttendanceRecord.objects.filter(session=session)
    return {
        'roster_count': records.count(),
        'present_count': records.filter(status=StaffAttendanceStatus.PRESENT).count(),
        'late_count': records.filter(status=StaffAttendanceStatus.LATE).count(),
        'absent_count': records.filter(status=StaffAttendanceStatus.ABSENT).count(),
        'excused_count': records.filter(status=StaffAttendanceStatus.EXCUSED).count(),
        'on_leave_count': records.filter(status=StaffAttendanceStatus.ON_LEAVE).count(),
        'unmarked_count': records.filter(status=StaffAttendanceStatus.UNMARKED).count(),
    }


def apply_staff_session_counts(session: StaffAttendanceSession) -> None:
    """Saves recomputed counters directly on session."""
    counts = compute_staff_session_counts(session)
    for field, val in counts.items():
        setattr(session, field, val)
    session.save(update_fields=list(counts.keys()) + ['updated_at'])


def validate_staff_session_date(
    date: datetime.date,
    shift: Shift,
    is_special_day: bool = False,
    special_day_reason: Optional[str] = None
) -> Tuple[bool, Optional[str]]:
    """Validate whether a staff attendance register can be opened per Section 2.3 & 2.9."""
    today = get_today()
    if date > today:
        return False, f"Staff attendance cannot be taken for future date {date} (today is {today})."

    # Weekday teaching check
    is_teaching = TeachingDay.objects.filter(weekday=date.weekday(), is_teaching=True).exists()
    if not is_teaching and not is_special_day:
        day_name = TeachingDay.WEEKDAY_NAMES.get(date.weekday(), str(date.weekday()))
        return False, f"{date} ({day_name}) is not a teaching day. A special working day reason is required."

    if is_special_day and (not special_day_reason or not special_day_reason.strip()):
        return False, "A reason is mandatory when opening a special working day register."

    # School closure check
    closure = SchoolClosure.objects.filter(
        is_active=True,
        start_date__lte=date,
        end_date__gte=date
    ).filter(
        models.Q(shift__isnull=True) | models.Q(shift=shift)
    ).first()
    if closure:
        shift_desc = f"shift '{closure.shift.name}'" if closure.shift else "all shifts"
        return False, f"School is closed from {closure.start_date} to {closure.end_date} for {shift_desc}: {closure.reason}."

    return True, None


def open_staff_session(
    date: datetime.date,
    shift: Shift,
    actor,
    special_day_reason: Optional[str] = None,
    request=None
) -> StaffAttendanceSession:
    """Open a staff attendance session per Section 4.1 & 4.8.
    
    Validates 2.3 and 2.7.
    Idempotent: returns existing session if one already exists for (date, shift).
    Otherwise creates OPEN session and bulk-creates records (UNMARKED or ON_LEAVE).
    Handles concurrent opens safely.
    """
    check_can_manage_staff_attendance(actor)

    is_special = (special_day_reason is not None)
    valid, err_msg = validate_staff_session_date(
        date, shift, is_special_day=is_special, special_day_reason=special_day_reason
    )
    if not valid:
        raise ValidationError(err_msg)

    # Check for existing session (idempotency)
    existing = StaffAttendanceSession.objects.filter(date=date, shift=shift).first()
    if existing:
        return existing

    # Check expected staff
    roster_result = expected_staff(date, shift)
    expected_items = roster_result.expected
    if not expected_items:
        raise ValidationError("Cannot open register: no staff members are expected for this shift on this date.")

    clean_special_reason = special_day_reason.strip() if is_special and special_day_reason else ''

    try:
        with transaction.atomic():
            session = StaffAttendanceSession.objects.create(
                date=date,
                shift=shift,
                status=StaffSessionStatus.OPEN,
                is_special_day=is_special,
                special_day_reason=clean_special_reason,
                opened_by=actor
            )

            # Build initial records
            records_to_create = []
            for item in expected_items:
                initial_status = (
                    StaffAttendanceStatus.ON_LEAVE
                    if item.status_on_date == StaffStatus.ON_LEAVE
                    else StaffAttendanceStatus.UNMARKED
                )
                records_to_create.append(StaffAttendanceRecord(
                    session=session,
                    staff=item.staff,
                    status=initial_status,
                    note='',
                    check_in_time=None,
                    marked_by=None,
                    marked_at=None
                ))

            StaffAttendanceRecord.objects.bulk_create(records_to_create)
            apply_staff_session_counts(session)

            record_audit_event(
                request=request,
                actor=actor,
                event_type="staff_attendance.session_opened",
                object_type="StaffAttendanceSession",
                object_id=str(session.pk),
                metadata={
                    "shift_id": str(shift.pk),
                    "shift_name": shift.name,
                    "date": str(date),
                    "is_special_day": is_special,
                    "special_day_reason": clean_special_reason,
                    "roster_count": session.roster_count,
                    "unmarked_count": session.unmarked_count,
                    "on_leave_count": session.on_leave_count,
                }
            )

            return session

    except IntegrityError:
        # Concurrent open race condition: fetch existing
        session = StaffAttendanceSession.objects.filter(date=date, shift=shift).first()
        if session:
            return session
        raise


def open_special_day(
    date: datetime.date,
    shift: Shift,
    special_day_reason: Optional[str] = None,
    actor=None,
    reason: Optional[str] = None,
    request=None
) -> StaffAttendanceSession:
    """Convenience alias for open_staff_session with a special working day reason (Section 4.8)."""
    eff_reason = reason if reason is not None else special_day_reason
    return open_staff_session(date, shift, actor, special_day_reason=eff_reason, request=request)


def refresh_staff_roster(session: StaffAttendanceSession, actor, request=None) -> Dict[str, Any]:
    """Refresh the roster for an OPEN staff session per Section 4.2.
    
    Adds records for staff who now belong to the expected roster.
    Never removes existing records.
    Reports staff now outside the roster.
    """
    check_can_manage_staff_attendance(actor)

    if session.status != StaffSessionStatus.OPEN:
        raise ValidationError("Only OPEN sessions can have their roster refreshed.")

    roster_result = expected_staff(session.date, session.shift)
    expected_staff_map = {item.staff.id: item for item in roster_result.expected}

    existing_records = list(session.records.select_related('staff').all())
    existing_staff_ids = {r.staff_id for r in existing_records}

    # Staff now in expected roster but missing from session records
    missing_staff_ids = set(expected_staff_map.keys()) - existing_staff_ids
    records_to_add = []
    for s_id in missing_staff_ids:
        item = expected_staff_map[s_id]
        initial_status = (
            StaffAttendanceStatus.ON_LEAVE
            if item.status_on_date == StaffStatus.ON_LEAVE
            else StaffAttendanceStatus.UNMARKED
        )
        records_to_add.append(StaffAttendanceRecord(
            session=session,
            staff=item.staff,
            status=initial_status,
            note='',
            check_in_time=None
        ))

    # Existing records for staff who are no longer in expected roster
    outside_roster = [r.staff for r in existing_records if r.staff_id not in expected_staff_map]

    with transaction.atomic():
        if records_to_add:
            StaffAttendanceRecord.objects.bulk_create(records_to_add)

        apply_staff_session_counts(session)

        record_audit_event(
            actor=actor,
            event_type="staff_attendance.roster_refreshed",
            object_type="StaffAttendanceSession",
            object_id=str(session.pk),
            metadata={
                "added_count": len(records_to_add),
                "outside_count": len(outside_roster),
                "roster_count": session.roster_count,
            }
        )

    return {
        'added_count': len(records_to_add),
        'outside_roster': outside_roster,
    }


def mark_staff(
    session: StaffAttendanceSession,
    staff: StaffMember,
    status: str,
    check_in_time: Optional[datetime.time] = None,
    note: str = '',
    actor=None,
    request=None
) -> StaffAttendanceRecord:
    """Mark a staff member's attendance in an OPEN session per Section 4.3.
    
    Enforces status validity, EXCUSED note requirement, check-in time rules,
    and self-marking prohibition (2.7).
    """
    check_can_manage_staff_attendance(actor)
    check_not_self_record(actor, staff, action="mark")

    if session.status != StaffSessionStatus.OPEN:
        raise ValidationError("Attendance marks cannot be changed on a submitted register.")

    if status not in StaffAttendanceStatus.values:
        raise ValidationError(f"Invalid attendance status: {status}")

    clean_note = (note or '').strip()
    if status == StaffAttendanceStatus.EXCUSED and not clean_note:
        raise ValidationError("A note is mandatory for EXCUSED status.")

    if check_in_time is not None and status not in [StaffAttendanceStatus.PRESENT, StaffAttendanceStatus.LATE]:
        raise ValidationError("Check-in time is only allowed with PRESENT or LATE status.")

    with transaction.atomic():
        record = StaffAttendanceRecord.objects.select_for_update().filter(
            session=session, staff=staff
        ).first()

        if not record:
            raise ValidationError(f"Staff member {staff} does not have a record in this session.")

        record.status = status
        record.check_in_time = check_in_time
        record.note = clean_note
        record.marked_by = actor
        record.marked_at = timezone.now()
        record.save()

        apply_staff_session_counts(session)

    return record


def mark_all_unmarked_present(session: StaffAttendanceSession, actor, request=None) -> int:
    """Bulk mark all UNMARKED records as PRESENT per Section 4.4.
    
    Touches only UNMARKED records that are not the actor's own.
    ON_LEAVE records remain untouched.
    """
    check_can_manage_staff_attendance(actor)

    if session.status != StaffSessionStatus.OPEN:
        raise ValidationError("Cannot mark records on a submitted register.")

    actor_staff = getattr(actor, 'staff_member', None)

    with transaction.atomic():
        qs = StaffAttendanceRecord.objects.filter(
            session=session,
            status=StaffAttendanceStatus.UNMARKED
        )
        if actor_staff:
            qs = qs.exclude(staff=actor_staff)

        updated_count = qs.update(
            status=StaffAttendanceStatus.PRESENT,
            marked_by=actor,
            marked_at=timezone.now()
        )

        apply_staff_session_counts(session)

        record_audit_event(
            request=request,
            actor=actor,
            event_type="staff_attendance.marked_all_present",
            object_type="StaffAttendanceSession",
            object_id=str(session.pk),
            metadata={
                "marked_count": updated_count,
                "session_id": str(session.pk),
            }
        )

    return updated_count


def submit_staff_session(session: StaffAttendanceSession, actor, request=None) -> StaffAttendanceSession:
    """Submit a staff attendance session per Section 4.5.
    
    Locks the session row.
    Refuses if not OPEN or if any record is UNMARKED.
    Stores final counts and sets SUBMITTED status.
    """
    check_can_manage_staff_attendance(actor)

    with transaction.atomic():
        locked_session = StaffAttendanceSession.objects.select_for_update().get(pk=session.pk)

        if locked_session.status != StaffSessionStatus.OPEN:
            raise ValidationError("This register has already been submitted.")

        unmarked_count = StaffAttendanceRecord.objects.filter(
            session=locked_session,
            status=StaffAttendanceStatus.UNMARKED
        ).count()

        if unmarked_count > 0:
            raise ValidationError(
                f"Cannot submit register: {unmarked_count} staff member(s) are still unmarked."
            )

        apply_staff_session_counts(locked_session)

        locked_session.status = StaffSessionStatus.SUBMITTED
        locked_session.submitted_by = actor
        locked_session.submitted_at = timezone.now()
        locked_session.save(update_fields=['status', 'submitted_by', 'submitted_at', 'updated_at'])

        record_audit_event(
            request=request,
            actor=actor,
            event_type="staff_attendance.session_submitted",
            object_type="StaffAttendanceSession",
            object_id=str(locked_session.pk),
            metadata={
                "date": str(locked_session.date),
                "shift_id": str(locked_session.shift_id),
                "shift_name": locked_session.shift.name,
                "roster_count": locked_session.roster_count,
                "present_count": locked_session.present_count,
                "late_count": locked_session.late_count,
                "absent_count": locked_session.absent_count,
                "excused_count": locked_session.excused_count,
                "on_leave_count": locked_session.on_leave_count,
            }
        )

        return locked_session


def correct_staff_record(
    record: StaffAttendanceRecord,
    new_status: str,
    new_note: str = '',
    new_check_in_time: Optional[datetime.time] = None,
    reason: str = '',
    actor=None,
    request=None
) -> StaffAttendanceCorrection:
    """Correct a SUBMITTED staff attendance record per Section 2.8 & 4.6.
    
    Enforces:
    - Session must be SUBMITTED
    - Actor must be ADMIN or HEAD_TEACHER
    - Self-correction is prohibited (2.7)
    - Non-blank reason required
    - Head Teacher edit window (STAFF_ATTENDANCE_HEAD_TEACHER_EDIT_DAYS)
    - No-change correction rejected
    - Status and check-in time validity rules
    - In one transaction creates append-only StaffAttendanceCorrection, updates record and session counts, audits.
    """
    check_can_manage_staff_attendance(actor)
    check_not_self_record(actor, record.staff, action="correct")

    if record.session.status != StaffSessionStatus.SUBMITTED:
        raise ValidationError("Only submitted attendance registers can be corrected.")

    clean_reason = (reason or '').strip()
    if not clean_reason:
        raise ValidationError("Correction reason is required.")

    # Role and edit window check
    is_admin = actor.is_superuser
    if not is_admin:
        roles = set(actor.roles.values_list('code', flat=True))
        is_admin = (RoleCode.ADMIN in roles)

    if not is_admin:
        # Head Teacher edit window check
        today = get_today()
        edit_days = getattr(settings, 'STAFF_ATTENDANCE_HEAD_TEACHER_EDIT_DAYS', 7)
        delta_days = (today - record.session.date).days
        if delta_days < 0 or delta_days > edit_days:
            raise PermissionDenied(
                f"Head Teacher can only correct records within {edit_days} days of today. "
                f"Register date was {record.session.date} ({delta_days} days ago)."
            )

    if new_status not in StaffAttendanceStatus.values:
        raise ValidationError(f"Invalid attendance status: {new_status}")

    clean_note = (new_note or '').strip()
    if new_status == StaffAttendanceStatus.EXCUSED and not clean_note:
        raise ValidationError("A note is mandatory for EXCUSED status.")

    if new_check_in_time is not None and new_status not in [StaffAttendanceStatus.PRESENT, StaffAttendanceStatus.LATE]:
        raise ValidationError("Check-in time is only allowed with PRESENT or LATE status.")

    # Reject no-change correction
    current_check_in = record.check_in_time
    if (
        record.status == new_status
        and record.note == clean_note
        and current_check_in == new_check_in_time
    ):
        raise ValidationError("Correction must change status, note, or check-in time.")

    with transaction.atomic():
        locked_session = StaffAttendanceSession.objects.select_for_update().get(pk=record.session.pk)

        old_status = record.status
        old_note = record.note
        old_check_in = record.check_in_time

        correction = StaffAttendanceCorrection.objects.create(
            record=record,
            old_status=old_status,
            new_status=new_status,
            old_note=old_note,
            new_note=clean_note,
            old_check_in_time=old_check_in,
            new_check_in_time=new_check_in_time,
            reason=clean_reason,
            actor=actor
        )

        record.status = new_status
        record.note = clean_note
        record.check_in_time = new_check_in_time
        record.save(update_fields=['status', 'note', 'check_in_time', 'updated_at'])

        apply_staff_session_counts(locked_session)

        record_audit_event(
            request=request,
            actor=actor,
            event_type="staff_attendance.record_corrected",
            object_type="StaffAttendanceRecord",
            object_id=str(record.pk),
            metadata={
                "session_id": str(locked_session.pk),
                "staff_id": str(record.staff_id),
                "staff_name": record.staff.full_name,
                "old_status": old_status,
                "new_status": new_status,
                "old_note": old_note,
                "new_note": clean_note,
                "old_check_in_time": str(old_check_in) if old_check_in else None,
                "new_check_in_time": str(new_check_in_time) if new_check_in_time else None,
                "reason": clean_reason,
                "correction_id": str(correction.pk),
            }
        )

        return correction
