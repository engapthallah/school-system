from datetime import time, datetime, timedelta
from typing import List, Dict, Any, Optional
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.academics.models import Shift, GradeLevel, Subject, GradeLevelSubject, AcademicYear, Section
from apps.core.services import record_audit_event
from apps.timetable.models import TeachingDay, Period, PeriodKind, SubjectWeeklyLoad, TimetableEntry


def update_teaching_days(days: List[int], actor=None, request=None) -> List[TeachingDay]:
    """
    Sets which weekdays are teaching days (0=Monday ... 6=Sunday).
    Refuses to switch off a weekday that has active entries, reporting how many.
    Audited.
    """
    days_set = set(int(d) for d in days)
    for d in days_set:
        if d < 0 or d > 6:
            raise ValidationError(f"Invalid weekday: {d}. Must be between 0 (Monday) and 6 (Sunday).")

    with transaction.atomic():
        all_days = TeachingDay.objects.all().order_by('weekday')
        if not all_days.exists():
            # If not initialized, initialize weekdays 0-6
            for w in range(7):
                TeachingDay.objects.create(weekday=w, order=w, is_teaching=False)
            all_days = TeachingDay.objects.all().order_by('weekday')

        # Check for active entries on days being switched off
        for td in all_days:
            should_be_teaching = td.weekday in days_set
            if td.is_teaching and not should_be_teaching:
                active_entries_count = TimetableEntry.objects.filter(
                    weekday=td.weekday,
                    is_active=True
                ).count()
                if active_entries_count > 0:
                    raise ValidationError(
                        f"Cannot disable {td.name} as a teaching day: {active_entries_count} active timetable entries exist."
                    )

        updated_days = []
        for td in all_days:
            new_is_teaching = td.weekday in days_set
            if td.is_teaching != new_is_teaching:
                td.is_teaching = new_is_teaching
                td.save()
            updated_days.append(td)

        record_audit_event(
            request=request,
            actor=actor,
            event_type="timetable.teaching_days_updated",
            object_type="TeachingDay",
            object_id="weekdays",
            metadata={
                "teaching_weekdays": sorted(list(days_set)),
                "teaching_days_count": len(days_set),
            }
        )

    return updated_days


def create_period(
    shift: Shift,
    name: str,
    order: int,
    start_time: time,
    end_time: time,
    kind: str = PeriodKind.LESSON,
    actor=None,
    request=None
) -> Period:
    """
    Creates a new period for a shift, validating all constraints:
    - end_time > start_time
    - shift start_time and end_time set
    - period inside shift bounds
    - unique (shift, order)
    - exclusion constraint (no overlap among active periods)
    Audited.
    """
    period = Period(
        shift=shift,
        name=name.strip(),
        order=order,
        start_time=start_time,
        end_time=end_time,
        kind=kind,
        is_active=True
    )
    period.full_clean()
    period.save()

    record_audit_event(
        request=request,
        actor=actor,
        event_type="timetable.period_created",
        object_type="Period",
        object_id=str(period.pk),
        metadata={
            "shift_id": str(shift.pk),
            "shift_name": shift.name,
            "name": period.name,
            "order": period.order,
            "start_time": period.start_time.strftime("%H:%M"),
            "end_time": period.end_time.strftime("%H:%M"),
            "kind": period.kind,
        }
    )
    return period


def update_period(
    period: Period,
    name: Optional[str] = None,
    order: Optional[int] = None,
    start_time: Optional[time] = None,
    end_time: Optional[time] = None,
    kind: Optional[str] = None,
    actor=None,
    request=None
) -> Period:
    """
    Updates period attributes.
    Refuses time change or conversion to BREAK if active TimetableEntries use the period.
    Audited.
    """
    times_changed = (
        (start_time is not None and start_time != period.start_time) or
        (end_time is not None and end_time != period.end_time)
    )
    kind_changed_to_break = (kind is not None and kind != period.kind and kind == PeriodKind.BREAK)

    if times_changed or kind_changed_to_break:
        active_entries_count = period.timetable_entries.filter(is_active=True).count()
        if active_entries_count > 0:
            if times_changed:
                raise ValidationError(
                    f"Cannot change period times while {active_entries_count} active timetable entries use this period."
                )
            if kind_changed_to_break:
                raise ValidationError(
                    f"Cannot change period kind to BREAK while {active_entries_count} active timetable entries use this period."
                )

    old_data = {
        "name": period.name,
        "order": period.order,
        "start_time": period.start_time.strftime("%H:%M"),
        "end_time": period.end_time.strftime("%H:%M"),
        "kind": period.kind,
    }

    if name is not None:
        period.name = name.strip()
    if order is not None:
        period.order = order
    if start_time is not None:
        period.start_time = start_time
    if end_time is not None:
        period.end_time = end_time
    if kind is not None:
        period.kind = kind

    period.full_clean()
    period.save()

    record_audit_event(
        request=request,
        actor=actor,
        event_type="timetable.period_updated",
        object_type="Period",
        object_id=str(period.pk),
        metadata={
            "shift_id": str(period.shift_id),
            "old": old_data,
            "new": {
                "name": period.name,
                "order": period.order,
                "start_time": period.start_time.strftime("%H:%M"),
                "end_time": period.end_time.strftime("%H:%M"),
                "kind": period.kind,
            }
        }
    )
    return period


def deactivate_period(period: Period, actor=None, request=None) -> Period:
    """
    Deactivates a period.
    Refuses if any active TimetableEntries use this period.
    Audited.
    """
    active_entries_count = period.timetable_entries.filter(is_active=True).count()
    if active_entries_count > 0:
        raise ValidationError(
            f"Cannot deactivate period while {active_entries_count} active timetable entries use this period."
        )

    period.is_active = False
    period.save()

    record_audit_event(
        request=request,
        actor=actor,
        event_type="timetable.period_deactivated",
        object_type="Period",
        object_id=str(period.pk),
        metadata={
            "shift_id": str(period.shift_id),
            "shift_name": period.shift.name,
            "name": period.name,
            "order": period.order,
        }
    )
    return period


def generate_period_template(
    shift: Shift,
    lesson_minutes: int,
    first_lesson_start: time,
    breaks: Optional[List[Dict[str, Any]]] = None,
    confirm: bool = False,
    actor=None,
    request=None
) -> List[Dict[str, Any]]:
    """
    Proposes a period template up to shift end time.
    Only allows creation if shift has no active periods yet.
    Returns proposed periods preview. If confirm=True, creates them atomically in DB.
    breaks is a list of dicts:
      e.g. [{'after_lesson': 2, 'duration_minutes': 15, 'name': 'Morning Break'}]
    """
    if shift.periods.filter(is_active=True).exists():
        raise ValidationError(f"Shift '{shift.name}' already has active periods. Cannot generate template.")

    if not shift.start_time or not shift.end_time:
        raise ValidationError(f"Shift '{shift.name}' must have start_time and end_time configured.")

    if lesson_minutes <= 0:
        raise ValidationError("Lesson duration must be greater than 0 minutes.")

    if first_lesson_start < shift.start_time:
        raise ValidationError(f"First lesson start ({first_lesson_start}) cannot be earlier than shift start ({shift.start_time}).")

    # Map breaks by after_lesson
    breaks_map = {}
    if breaks:
        for b in breaks:
            after_lesson = int(b.get('after_lesson', 0))
            breaks_map[after_lesson] = {
                'duration_minutes': int(b.get('duration_minutes', 15)),
                'name': b.get('name', 'Break').strip(),
            }

    # Generate sequential periods
    proposed = []
    dummy_date = datetime(2000, 1, 1)
    current_dt = datetime.combine(dummy_date, first_lesson_start)
    shift_end_dt = datetime.combine(dummy_date, shift.end_time)

    lesson_num = 1
    order = 1

    while True:
        lesson_end_dt = current_dt + timedelta(minutes=lesson_minutes)
        if lesson_end_dt > shift_end_dt:
            break

        proposed.append({
            'name': f"Period {lesson_num}",
            'order': order,
            'start_time': current_dt.time(),
            'end_time': lesson_end_dt.time(),
            'kind': PeriodKind.LESSON,
        })
        order += 1
        current_dt = lesson_end_dt

        # Check if a break is configured after this lesson
        if lesson_num in breaks_map:
            break_info = breaks_map[lesson_num]
            break_end_dt = current_dt + timedelta(minutes=break_info['duration_minutes'])
            if break_end_dt <= shift_end_dt:
                proposed.append({
                    'name': break_info['name'],
                    'order': order,
                    'start_time': current_dt.time(),
                    'end_time': break_end_dt.time(),
                    'kind': PeriodKind.BREAK,
                })
                order += 1
                current_dt = break_end_dt

        lesson_num += 1

    if not proposed:
        raise ValidationError(
            f"No periods could be fitted between first lesson start ({first_lesson_start}) and shift end ({shift.end_time}) with {lesson_minutes} min lessons."
        )

    if confirm:
        with transaction.atomic():
            created_periods = []
            for item in proposed:
                p = Period.objects.create(
                    shift=shift,
                    name=item['name'],
                    order=item['order'],
                    start_time=item['start_time'],
                    end_time=item['end_time'],
                    kind=item['kind'],
                    is_active=True
                )
                created_periods.append(p)

            record_audit_event(
                request=request,
                actor=actor,
                event_type="timetable.period_template_generated",
                object_type="Shift",
                object_id=str(shift.pk),
                metadata={
                    "shift_name": shift.name,
                    "lesson_minutes": lesson_minutes,
                    "first_lesson_start": first_lesson_start.strftime("%H:%M"),
                    "periods_created": len(created_periods),
                }
            )
            # Return created periods representation
            return [
                {
                    'id': str(p.pk),
                    'name': p.name,
                    'order': p.order,
                    'start_time': p.start_time,
                    'end_time': p.end_time,
                    'kind': p.kind,
                }
                for p in created_periods
            ]

    return proposed


def set_subject_weekly_load(
    grade_level: GradeLevel,
    subject: Subject,
    periods_per_week: int,
    actor=None,
    request=None
) -> SubjectWeeklyLoad:
    """
    Sets or updates the target weekly load for a subject in a grade level.
    Subject must be taught in that grade.
    Audited.
    """
    if periods_per_week <= 0:
        raise ValidationError("Periods per week must be at least 1.")

    if not GradeLevelSubject.objects.filter(grade_level=grade_level, subject=subject).exists():
        raise ValidationError(f"Subject '{subject.name}' is not taught in grade '{grade_level.name}'.")

    with transaction.atomic():
        load = SubjectWeeklyLoad.objects.filter(grade_level=grade_level, subject=subject, is_active=True).first()
        old_val = load.periods_per_week if load else None

        if load:
            load.periods_per_week = periods_per_week
            load.save()
        else:
            load = SubjectWeeklyLoad.objects.create(
                grade_level=grade_level,
                subject=subject,
                periods_per_week=periods_per_week,
                is_active=True
            )

        record_audit_event(
            request=request,
            actor=actor,
            event_type="timetable.weekly_load_set",
            object_type="SubjectWeeklyLoad",
            object_id=str(load.pk),
            metadata={
                "grade_level": grade_level.name,
                "subject": subject.name,
                "old_periods_per_week": old_val,
                "new_periods_per_week": periods_per_week,
            }
        )

    return load


def clear_subject_weekly_load(
    grade_level: GradeLevel,
    subject: Subject,
    actor=None,
    request=None
) -> bool:
    """
    Clears (deactivates) the weekly load for a subject in a grade level.
    Audited.
    """
    with transaction.atomic():
        load = SubjectWeeklyLoad.objects.filter(grade_level=grade_level, subject=subject, is_active=True).first()
        if not load:
            return False

        old_val = load.periods_per_week
        load.is_active = False
        load.save()

        record_audit_event(
            request=request,
            actor=actor,
            event_type="timetable.weekly_load_cleared",
            object_type="SubjectWeeklyLoad",
            object_id=str(load.pk),
            metadata={
                "grade_level": grade_level.name,
                "subject": subject.name,
                "periods_per_week": old_val,
            }
        )
        return True


def bulk_set_grade_weekly_loads(
    grade_level: GradeLevel,
    loads_map: Dict[str, Optional[int]],
    actor=None,
    request=None
) -> Dict[str, Any]:
    """
    Bulk setter for weekly loads of subjects in one grade level.
    loads_map maps subject_id (str/UUID) to periods_per_week (int) or None/0 to clear.
    Audited.
    """
    updated = 0
    cleared = 0

    with transaction.atomic():
        for subject_id, periods in loads_map.items():
            subject = Subject.objects.get(pk=subject_id)
            if periods is not None and int(periods) > 0:
                set_subject_weekly_load(grade_level, subject, int(periods), actor=actor, request=request)
                updated += 1
            else:
                if clear_subject_weekly_load(grade_level, subject, actor=actor, request=request):
                    cleared += 1

        record_audit_event(
            request=request,
            actor=actor,
            event_type="timetable.grade_weekly_loads_bulk_updated",
            object_type="GradeLevel",
            object_id=str(grade_level.pk),
            metadata={
                "grade_level": grade_level.name,
                "updated_count": updated,
                "cleared_count": cleared,
            }
        )

    return {"updated": updated, "cleared": cleared}
