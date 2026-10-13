import datetime
from typing import Optional, List, Dict, Tuple
from django.conf import settings
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction, IntegrityError, models
from django.utils import timezone

from apps.accounts.permissions import RoleCode
from apps.academics.models import Section, Shift
from apps.attendance.models import (
    SchoolClosure,
    AttendanceSession,
    AttendanceRecord,
    AttendanceStatus,
    SessionStatus,
)
from apps.attendance.selectors import (
    validate_attendance_date,
    roster_for,
)
from apps.core import clock
get_today = lambda: clock.get_today()
from apps.core.services import record_audit_event
from apps.staff.models import ClassTeacherAssignment
from apps.students.models import Student


class StaleSaveError(Exception):
    """Raised when an optimistic concurrency version check fails on AttendanceSession."""
    pass


def check_can_take_attendance(actor, section: Section, date: datetime.date) -> Tuple[bool, bool]:
    """Check whether actor is permitted to take or edit attendance for section on date.

    Returns:
        (allowed: bool, on_behalf: bool)
    Raises:
        PermissionDenied if actor is not permitted.
    """
    if not actor or not actor.is_authenticated:
        raise PermissionDenied("Authentication required to take attendance.")
    if actor.is_superuser:
        return True, True

    roles = set(actor.roles.values_list('code', flat=True))
    if RoleCode.ADMIN in roles or RoleCode.HEAD_TEACHER in roles:
        # Check if actor is the active class teacher for this section on that date
        cta = ClassTeacherAssignment.objects.filter(
            section=section,
            staff__user=actor,
            is_active=True,
            start_date__lte=date
        ).filter(models.Q(end_date__isnull=True) | models.Q(end_date__gte=date)).first()
        is_ct = (cta is not None)
        return True, not is_ct

    if RoleCode.TEACHER in roles:
        cta = ClassTeacherAssignment.objects.filter(
            section=section,
            staff__user=actor,
            is_active=True,
            start_date__lte=date
        ).filter(models.Q(end_date__isnull=True) | models.Q(end_date__gte=date)).first()
        if not cta:
            raise PermissionDenied("Only the designated class teacher, Admin, or Head Teacher can take attendance.")

        today = get_today()
        edit_days = getattr(settings, 'ATTENDANCE_TEACHER_EDIT_DAYS', 2)
        earliest_allowed = today - datetime.timedelta(days=edit_days)
        if date < earliest_allowed:
            raise PermissionDenied(f"Attendance date {date} is outside the teacher edit window of {edit_days} days.")
        if date > today:
            raise PermissionDenied("Attendance cannot be taken for future dates.")
        return True, False

    raise PermissionDenied("You do not have permission to take or modify attendance.")


def compute_session_counts(session: AttendanceSession) -> Dict[str, int]:
    """Recomputes counts from attendance records for a session."""
    records = AttendanceRecord.objects.filter(session=session)
    roster_items = roster_for(session.section, session.date)
    return {
        'roster_count': len(roster_items),
        'present_count': records.filter(status=AttendanceStatus.PRESENT).count(),
        'absent_count': records.filter(status=AttendanceStatus.ABSENT).count(),
        'late_count': records.filter(status=AttendanceStatus.LATE).count(),
        'excused_count': records.filter(status=AttendanceStatus.EXCUSED).count(),
    }


def open_session(section: Section, date: datetime.date, actor) -> AttendanceSession:
    """Open an attendance session for section and date per Section 4.1.

    Validates 2.3 and 2.6.
    If session exists, returns it (idempotent).
    Otherwise, in one transaction creates the DRAFT session with zero records.
    Records are created per-student on demand when tapped.
    Handles concurrent opens gracefully.
    """
    valid, msg = validate_attendance_date(section, date)
    if not valid:
        raise ValidationError(msg)

    allowed, on_behalf = check_can_take_attendance(actor, section, date)

    # Fast path: already created
    existing = AttendanceSession.objects.filter(section=section, date=date).first()
    if existing:
        return existing

    cta = ClassTeacherAssignment.objects.filter(
        section=section,
        is_active=True,
        start_date__lte=date
    ).filter(models.Q(end_date__isnull=True) | models.Q(end_date__gte=date)).select_related('staff').first()
    class_teacher_staff = cta.staff if cta else None

    roster_items = roster_for(section, date, requesting_user=actor)

    try:
        with transaction.atomic():
            session, created = AttendanceSession.objects.get_or_create(
                section=section,
                date=date,
                defaults={
                    'shift': section.shift,
                    'academic_year': section.academic_year,
                    'status': SessionStatus.DRAFT,
                    'opened_by': actor,
                    'taken_by_staff': class_teacher_staff,
                    'on_behalf': on_behalf,
                    'roster_count': len(roster_items),
                    'present_count': 0,
                    'absent_count': 0,
                    'late_count': 0,
                    'excused_count': 0,
                }
            )
            if not created:
                return session

            record_audit_event(
                actor=actor,
                event_type="attendance.session_opened",
                object_type="AttendanceSession",
                object_id=str(session.pk),
                metadata={
                    "section_id": str(section.pk),
                    "section_name": section.name,
                    "date": str(date),
                    "roster_count": len(roster_items),
                    "on_behalf": on_behalf,
                }
            )
            return session
    except IntegrityError:
        return AttendanceSession.objects.get(section=section, date=date)


def refresh_roster(session: AttendanceSession, actor, expected_version: Optional[int] = None) -> int:
    """Refresh roster count for an AttendanceSession.

    Updates roster_count for newly enrolled students; does not create records for untapped students;
    audited with the number added.
    """
    if session.status != SessionStatus.DRAFT:
        raise ValidationError("Cannot refresh roster for a submitted attendance session.")

    check_can_take_attendance(actor, session.section, session.date)

    with transaction.atomic():
        locked_session = AttendanceSession.objects.select_for_update().get(pk=session.pk)
        if locked_session.status != SessionStatus.DRAFT:
            raise ValidationError("Cannot refresh roster for a submitted attendance session.")

        if expected_version is not None and locked_session.version != int(expected_version):
            raise StaleSaveError(
                f"Session was modified by another request. Expected version {expected_version}, found {locked_session.version}."
            )

        roster_items = roster_for(locked_session.section, locked_session.date, requesting_user=actor)
        old_count = locked_session.roster_count
        new_count = len(roster_items)
        added_count = max(0, new_count - old_count)

        if added_count > 0:
            locked_session.version += 1
            locked_session.roster_count = new_count
            locked_session.save(update_fields=['roster_count', 'version'])
            session.version = locked_session.version

            record_audit_event(
                actor=actor,
                event_type="attendance.roster_refreshed",
                object_type="AttendanceSession",
                object_id=str(locked_session.pk),
                metadata={
                    "added_count": added_count,
                    "total_roster_count": locked_session.roster_count,
                }
            )

        return added_count


def mark_student(
    session: AttendanceSession,
    student: Student,
    status: str,
    note: str,
    actor,
    expected_version: Optional[int] = None
) -> AttendanceRecord:
    """Mark a student's attendance in an OPEN session per Section 4.3.

    EXCUSED requires a note. SUBMITTED sessions reject direct marking.
    Idempotent. Updates session counters.
    """
    if session.status != SessionStatus.DRAFT:
        raise ValidationError("Direct marking is prohibited on submitted attendance sessions. Use corrections.")

    check_can_take_attendance(actor, session.section, session.date)

    if status not in AttendanceStatus.values:
        raise ValidationError(f"Invalid attendance status: {status}")

    note_clean = (note or '').strip()
    if status == AttendanceStatus.EXCUSED and not note_clean:
        raise ValidationError("Excused attendance requires an explanatory note.")

    with transaction.atomic():
        locked_session = AttendanceSession.objects.select_for_update().get(pk=session.pk)
        if locked_session.status != SessionStatus.DRAFT:
            raise ValidationError("Direct marking is prohibited on submitted attendance sessions.")

        if expected_version is not None and locked_session.version != int(expected_version):
            raise StaleSaveError(
                f"Session was modified by another request. Expected version {expected_version}, found {locked_session.version}."
            )

        record = AttendanceRecord.objects.select_for_update().filter(session=locked_session, student=student).first()
        if not record:
            record = AttendanceRecord.objects.create(
                session=locked_session,
                student=student,
                status=status,
                note=note_clean,
                marked_by=actor,
                marked_at=timezone.now()
            )
        else:
            record.status = status
            record.note = note_clean
            record.marked_by = actor
            record.marked_at = timezone.now()
            record.save(update_fields=['status', 'note', 'marked_by', 'marked_at', 'updated_at'])

        locked_session.version += 1
        counts = compute_session_counts(locked_session)
        for k, v in counts.items():
            setattr(locked_session, k, v)
        locked_session.save(update_fields=list(counts.keys()) + ['version'])
        session.version = locked_session.version

        return record


def mark_all(session: AttendanceSession, status: str, actor, expected_version: Optional[int] = None) -> int:
    """Bulk mark all students in an OPEN session per Section 4.4.

    EXCUSED is not allowed in bulk. Updates session counters and audits.
    """
    if session.status != SessionStatus.DRAFT:
        raise ValidationError("Cannot bulk mark a submitted attendance session.")

    check_can_take_attendance(actor, session.section, session.date)

    if status == AttendanceStatus.EXCUSED:
        raise ValidationError("EXCUSED status is not allowed for bulk marking. Excused attendance requires an individual note.")

    if status not in (AttendanceStatus.PRESENT, AttendanceStatus.ABSENT, AttendanceStatus.LATE):
        raise ValidationError(f"Invalid status for bulk marking: {status}")

    with transaction.atomic():
        locked_session = AttendanceSession.objects.select_for_update().get(pk=session.pk)
        if locked_session.status != SessionStatus.DRAFT:
            raise ValidationError("Cannot bulk mark a submitted attendance session.")

        if expected_version is not None and locked_session.version != int(expected_version):
            raise StaleSaveError(
                f"Session was modified by another request. Expected version {expected_version}, found {locked_session.version}."
            )

        now = timezone.now()
        roster_items = roster_for(locked_session.section, locked_session.date, requesting_user=actor)

        existing_records = {
            r.student_id: r
            for r in AttendanceRecord.objects.select_for_update().filter(session=locked_session)
        }

        records_to_create = []
        records_to_update = []
        for item in roster_items:
            student = item.student
            if student.id in existing_records:
                rec = existing_records[student.id]
                rec.status = status
                rec.marked_by = actor
                rec.marked_at = now
                records_to_update.append(rec)
            else:
                records_to_create.append(
                    AttendanceRecord(
                        session=locked_session,
                        student=student,
                        status=status,
                        marked_by=actor,
                        marked_at=now
                    )
                )

        if records_to_create:
            AttendanceRecord.objects.bulk_create(records_to_create)
        if records_to_update:
            AttendanceRecord.objects.bulk_update(records_to_update, ['status', 'marked_by', 'marked_at', 'updated_at'])

        affected = len(records_to_create) + len(records_to_update)

        locked_session.version += 1
        counts = compute_session_counts(locked_session)
        for k, v in counts.items():
            setattr(locked_session, k, v)
        locked_session.save(update_fields=list(counts.keys()) + ['version'])
        session.version = locked_session.version

        record_audit_event(
            actor=actor,
            event_type="attendance.mark_all",
            object_type="AttendanceSession",
            object_id=str(locked_session.pk),
            metadata={
                "status": status,
                "affected_count": affected,
            }
        )

        return affected


def submit_session(session: AttendanceSession, actor, expected_version: Optional[int] = None) -> Tuple[AttendanceSession, str]:
    """Submit an attendance session per Section 4.5.

    Row-locks session.
    If already SUBMITTED, returns cleanly with message (safe for concurrent clicks).
    Validates records (e.g. EXCUSED must have a note).
    Recomputes counts and writes AuditEvent.
    """
    with transaction.atomic():
        locked_session = AttendanceSession.objects.select_for_update().get(pk=session.pk)
        if locked_session.status == SessionStatus.SUBMITTED:
            return locked_session, "Attendance session has already been submitted."

        if expected_version is not None and locked_session.version != int(expected_version):
            raise StaleSaveError(
                f"Session was modified by another request. Expected version {expected_version}, found {locked_session.version}."
            )

        check_can_take_attendance(actor, locked_session.section, locked_session.date)

        # Validate records: ensure any EXCUSED has note
        invalid_excused = AttendanceRecord.objects.filter(
            session=locked_session,
            status=AttendanceStatus.EXCUSED,
        ).filter(models.Q(note__isnull=True) | models.Q(note__exact=''))
        if invalid_excused.exists():
            raise ValidationError("All students marked EXCUSED must have an explanatory note before submission.")

        counts = compute_session_counts(locked_session)

        # Check on_behalf
        cta = ClassTeacherAssignment.objects.filter(
            section=locked_session.section,
            is_active=True,
            start_date__lte=locked_session.date
        ).filter(models.Q(end_date__isnull=True) | models.Q(end_date__gte=locked_session.date)).select_related('staff__user').first()
        is_class_teacher = (cta is not None and cta.staff.user_id == actor.id)
        on_behalf = not is_class_teacher

        locked_session.version += 1
        for k, v in counts.items():
            setattr(locked_session, k, v)

        locked_session.status = SessionStatus.SUBMITTED
        locked_session.submitted_by = actor
        locked_session.submitted_at = timezone.now()
        locked_session.on_behalf = on_behalf
        locked_session.save(update_fields=list(counts.keys()) + ['version', 'status', 'submitted_by', 'submitted_at', 'on_behalf'])
        session.version = locked_session.version

        record_audit_event(
            actor=actor,
            event_type="attendance.session_submitted",
            object_type="AttendanceSession",
            object_id=str(locked_session.pk),
            metadata={
                "date": str(locked_session.date),
                "section_id": str(locked_session.section_id),
                "section_name": locked_session.section.name,
                "on_behalf": on_behalf,
                **counts
            }
        )

        return locked_session, "Attendance submitted successfully."


def correct_record(
    record: AttendanceRecord,
    new_status: str,
    new_note: str,
    reason: str,
    actor,
    new_arrival_time=None
):
    """Correct an existing attendance record per Section 4.6.

    Allowed for the class teacher inside the ATTENDANCE_TEACHER_EDIT_DAYS window
    and for Admin/Head Teacher at any time within the academic year.
    Requires a non-blank reason.
    Atomically locks session, updates record and session counts, and writes AuditEvent.
    A correction that changes nothing is rejected.
    """
    if not actor or not actor.is_authenticated:
        raise PermissionDenied("Authentication required to correct attendance.")

    if not reason or not reason.strip():
        raise ValidationError("A reason is required to correct attendance records.")

    reason = reason.strip()

    if new_status not in AttendanceStatus.values:
        raise ValidationError(f"Invalid attendance status: {new_status}")

    new_note_clean = (new_note or '').strip()
    if new_status == AttendanceStatus.EXCUSED and not new_note_clean:
        raise ValidationError("Excused attendance requires an explanatory note.")

    # A correction that changes nothing is rejected
    if record.status == new_status and (record.note or '').strip() == new_note_clean and (new_arrival_time is None or record.arrival_time == new_arrival_time):
        raise ValidationError("Correction rejected: no change made to status or note.")

    session = record.session
    year = session.section.academic_year
    today = get_today()

    if session.date < year.start_date or session.date > year.end_date:
        raise ValidationError(f"Attendance date {session.date} is outside the academic year.")

    roles = set(actor.roles.values_list('code', flat=True)) if hasattr(actor, 'roles') else set()
    is_admin_or_ht = actor.is_superuser or RoleCode.ADMIN in roles or RoleCode.HEAD_TEACHER in roles

    if not is_admin_or_ht:
        if RoleCode.TEACHER in roles:
            cta = ClassTeacherAssignment.objects.filter(
                section=session.section,
                staff__user=actor,
                is_active=True,
                start_date__lte=session.date
            ).filter(models.Q(end_date__isnull=True) | models.Q(end_date__gte=session.date)).first()
            if not cta:
                raise PermissionDenied("Only the designated class teacher, Admin, or Head Teacher can correct attendance.")

            edit_days = getattr(settings, 'ATTENDANCE_TEACHER_EDIT_DAYS', 2)
            earliest_allowed = today - datetime.timedelta(days=edit_days)
            if session.date < earliest_allowed:
                raise PermissionDenied(f"Teacher edit window of {edit_days} days has expired for date {session.date}.")
        else:
            raise PermissionDenied("You do not have permission to correct attendance.")

    with transaction.atomic():
        locked_session = AttendanceSession.objects.select_for_update().get(pk=session.pk)
        locked_record = AttendanceRecord.objects.select_for_update().get(pk=record.pk)

        old_status = locked_record.status
        old_note = locked_record.note
        old_arrival_time = locked_record.arrival_time

        locked_record.status = new_status
        locked_record.note = new_note_clean
        update_fields = ['status', 'note', 'updated_at']
        if new_arrival_time is not None:
            locked_record.arrival_time = new_arrival_time
            update_fields.append('arrival_time')
        locked_record.save(update_fields=update_fields)

        counts = compute_session_counts(locked_session)
        for k, v in counts.items():
            setattr(locked_session, k, v)
        locked_session.save(update_fields=list(counts.keys()))

        record_audit_event(
            actor=actor,
            event_type="attendance.record_corrected",
            object_type="AttendanceRecord",
            object_id=str(locked_record.pk),
            metadata={
                "session_id": str(locked_session.pk),
                "student_id": str(locked_record.student_id),
                "old_status": old_status,
                "new_status": new_status,
                "old_note": old_note,
                "new_note": new_note_clean,
                "old_arrival_time": str(old_arrival_time) if old_arrival_time else None,
                "new_arrival_time": str(locked_record.arrival_time) if locked_record.arrival_time else None,
                "reason": reason,
                **counts
            }
        )

        return locked_record


# --- CLOSURE SERVICES (Section 2.9, 4.7) ---

def create_closure(
    start_date: datetime.date,
    end_date: datetime.date,
    reason: str,
    shift: Optional[Shift] = None,
    actor=None,
    ip_address: Optional[str] = None
) -> SchoolClosure:
    """Create a new SchoolClosure per Section 2.9 and 4.7."""
    if end_date < start_date:
        raise ValidationError("End date cannot be earlier than start date.")

    if not reason or not reason.strip():
        raise ValidationError("Closure reason is required.")

    reason = reason.strip()

    conflicts_qs = AttendanceSession.objects.filter(
        status__in=[SessionStatus.SUBMITTED, SessionStatus.LOCKED],
        date__gte=start_date,
        date__lte=end_date
    )
    if shift is not None:
        conflicts_qs = conflicts_qs.filter(section__shift=shift)

    conflicts = list(conflicts_qs.select_related('section').order_by('date', 'section__name'))

    from .models import StaffAttendanceSession
    staff_conflicts_qs = StaffAttendanceSession.objects.filter(
        status=SessionStatus.SUBMITTED,
        date__gte=start_date,
        date__lte=end_date
    )
    if shift is not None:
        staff_conflicts_qs = staff_conflicts_qs.filter(shift=shift)

    staff_conflicts = list(staff_conflicts_qs.select_related('shift').order_by('date', 'shift__name'))

    conflict_msgs = []
    for c in conflicts[:5]:
        conflict_msgs.append(f"{c.section.name} on {c.date}")
    for sc in staff_conflicts[:5]:
        conflict_msgs.append(f"Staff ({sc.shift.name}) on {sc.date}")

    total_conflicts = len(conflicts) + len(staff_conflicts)
    if conflict_msgs:
        displayed = conflict_msgs[:5]
        more = f" and {total_conflicts - len(displayed)} more" if total_conflicts > len(displayed) else ""
        raise ValidationError(
            f"Cannot create closure: submitted attendance sessions exist on affected dates: {', '.join(displayed)}{more}."
        )

    with transaction.atomic():
        closure = SchoolClosure.objects.create(
            start_date=start_date,
            end_date=end_date,
            reason=reason,
            shift=shift,
            is_active=True,
            created_by=actor
        )

        record_audit_event(
            actor=actor,
            event_type="attendance.closure_created",
            object_type="SchoolClosure",
            object_id=str(closure.pk),
            metadata={
                "start_date": str(start_date),
                "end_date": str(end_date),
                "reason": reason,
                "shift_id": str(shift.pk) if shift else None,
                "shift_name": shift.name if shift else "All Shifts",
            }
        )

    return closure


def update_closure(
    closure: SchoolClosure,
    start_date: Optional[datetime.date] = None,
    end_date: Optional[datetime.date] = None,
    reason: Optional[str] = None,
    shift=...,
    actor=None,
    ip_address: Optional[str] = None
) -> SchoolClosure:
    """Update an existing SchoolClosure per Section 2.9 and 4.7."""
    new_start = start_date if start_date is not None else closure.start_date
    new_end = end_date if end_date is not None else closure.end_date
    new_shift = shift if shift is not ... else closure.shift
    new_reason = reason.strip() if reason is not None else closure.reason

    if new_end < new_start:
        raise ValidationError("End date cannot be earlier than start date.")

    if not new_reason:
        raise ValidationError("Closure reason is required.")

    if new_start != closure.start_date or new_end != closure.end_date or new_shift != closure.shift:
        conflicts_qs = AttendanceSession.objects.filter(
            status__in=[SessionStatus.SUBMITTED, SessionStatus.LOCKED],
            date__gte=new_start,
            date__lte=new_end
        )
        if new_shift is not None:
            conflicts_qs = conflicts_qs.filter(section__shift=new_shift)

        conflicts = list(conflicts_qs.select_related('section').order_by('date', 'section__name'))

        from .models import StaffAttendanceSession
        staff_conflicts_qs = StaffAttendanceSession.objects.filter(
            status=SessionStatus.SUBMITTED,
            date__gte=new_start,
            date__lte=new_end
        )
        if new_shift is not None:
            staff_conflicts_qs = staff_conflicts_qs.filter(shift=new_shift)

        staff_conflicts = list(staff_conflicts_qs.select_related('shift').order_by('date', 'shift__name'))

        conflict_msgs = []
        for c in conflicts[:5]:
            conflict_msgs.append(f"{c.section.name} on {c.date}")
        for sc in staff_conflicts[:5]:
            conflict_msgs.append(f"Staff ({sc.shift.name}) on {sc.date}")

        total_conflicts = len(conflicts) + len(staff_conflicts)
        if conflict_msgs:
            displayed = conflict_msgs[:5]
            more = f" and {total_conflicts - len(displayed)} more" if total_conflicts > len(displayed) else ""
            raise ValidationError(
                f"Cannot update closure: submitted attendance sessions exist on affected dates: {', '.join(displayed)}{more}."
            )

    with transaction.atomic():
        old_data = {
            "start_date": str(closure.start_date),
            "end_date": str(closure.end_date),
            "reason": closure.reason,
            "shift_id": str(closure.shift_id) if closure.shift_id else None,
        }

        closure.start_date = new_start
        closure.end_date = new_end
        closure.shift = new_shift
        closure.reason = new_reason
        closure.save()

        record_audit_event(
            actor=actor,
            event_type="attendance.closure_updated",
            object_type="SchoolClosure",
            object_id=str(closure.pk),
            metadata={
                "old": old_data,
                "new": {
                    "start_date": str(new_start),
                    "end_date": str(new_end),
                    "reason": new_reason,
                    "shift_id": str(new_shift.pk) if new_shift else None,
                }
            }
        )

    return closure


def deactivate_closure(
    closure: SchoolClosure,
    actor=None,
    ip_address: Optional[str] = None
) -> SchoolClosure:
    """Deactivate a SchoolClosure per Section 2.9."""
    with transaction.atomic():
        closure.is_active = False
        closure.save()

        record_audit_event(
            actor=actor,
            event_type="attendance.closure_deactivated",
            object_type="SchoolClosure",
            object_id=str(closure.pk),
            metadata={
                "start_date": str(closure.start_date),
                "end_date": str(closure.end_date),
                "reason": closure.reason,
                "shift_id": str(closure.shift_id) if closure.shift_id else None,
            }
        )

    return closure
