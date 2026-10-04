import datetime
from typing import Optional, List
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.academics.models import Shift
from apps.attendance.models import SchoolClosure, AttendanceSession, SessionStatus
from apps.core.services import record_audit_event


def create_closure(
    start_date: datetime.date,
    end_date: datetime.date,
    reason: str,
    shift: Optional[Shift] = None,
    actor=None,
    ip_address: Optional[str] = None
) -> SchoolClosure:
    """Create a new SchoolClosure per Section 2.9 and 4.7.

    A closure cannot be created over dates on which a SUBMITTED session
    already exists for an affected section (the service lists conflicts and refuses).
    """
    if end_date < start_date:
        raise ValidationError("End date cannot be earlier than start date.")

    if not reason or not reason.strip():
        raise ValidationError("Closure reason is required.")

    reason = reason.strip()

    # Conflict check: submitted sessions on affected dates
    conflicts_qs = AttendanceSession.objects.filter(
        status=SessionStatus.SUBMITTED,
        date__gte=start_date,
        date__lte=end_date
    )
    if shift is not None:
        conflicts_qs = conflicts_qs.filter(section__shift=shift)

    conflicts = list(conflicts_qs.select_related('section').order_by('date', 'section__name'))
    if conflicts:
        conflict_msgs = [f"{c.section.name} on {c.date}" for c in conflicts[:5]]
        more = f" and {len(conflicts) - 5} more" if len(conflicts) > 5 else ""
        raise ValidationError(
            f"Cannot create closure: submitted attendance sessions exist on affected dates: {', '.join(conflict_msgs)}{more}."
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
    """Update an existing SchoolClosure per Section 2.9 and 4.7.

    A closure cannot be extended over dates on which a SUBMITTED session
    already exists for an affected section.
    """
    new_start = start_date if start_date is not None else closure.start_date
    new_end = end_date if end_date is not None else closure.end_date
    new_shift = shift if shift is not ... else closure.shift
    new_reason = reason.strip() if reason is not None else closure.reason

    if new_end < new_start:
        raise ValidationError("End date cannot be earlier than start date.")

    if not new_reason:
        raise ValidationError("Closure reason is required.")

    # Conflict check if dates or shift are changed
    if new_start != closure.start_date or new_end != closure.end_date or new_shift != closure.shift:
        conflicts_qs = AttendanceSession.objects.filter(
            status=SessionStatus.SUBMITTED,
            date__gte=new_start,
            date__lte=new_end
        )
        if new_shift is not None:
            conflicts_qs = conflicts_qs.filter(section__shift=new_shift)

        conflicts = list(conflicts_qs.select_related('section').order_by('date', 'section__name'))
        if conflicts:
            conflict_msgs = [f"{c.section.name} on {c.date}" for c in conflicts[:5]]
            more = f" and {len(conflicts) - 5} more" if len(conflicts) > 5 else ""
            raise ValidationError(
                f"Cannot update closure: submitted attendance sessions exist on affected dates: {', '.join(conflict_msgs)}{more}."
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
    """Deactivate a SchoolClosure per Section 2.9 (closures are ended/reduced, never hard deleted)."""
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
