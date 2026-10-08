from datetime import time, datetime, timedelta
from typing import List, Dict, Any, Optional
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.academics.models import Shift, GradeLevel, Subject, GradeLevelSubject, AcademicYear, Section
from apps.staff.models import StaffMember, StaffStatus, SubjectTeacherAssignment
from apps.core.services import record_audit_event
from apps.timetable.models import TeachingDay, Period, PeriodKind, SubjectWeeklyLoad, TimetableEntry
from simple_history.utils import bulk_create_with_history, bulk_update_with_history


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


def place_entry(
    section: Section,
    weekday: int,
    period: Period,
    subject: Subject,
    actor=None,
    request=None
) -> tuple[TimetableEntry, List[str]]:
    """
    Places a subject in a day/period cell for a section in one transaction with row locks:
    - weekday must be an active teaching day
    - period must be active, LESSON, and belong to section's shift
    - section must be active and academic year not archived
    - subject must be taught in section's grade level
    - teacher taken from ACTIVE SubjectTeacherAssignment for (section, subject)
    - teacher must be ACTIVE (warning if ON_LEAVE/SUSPENDED, error if LEFT) and work section's shift
    - cell must be empty, teacher must be free at that weekday and time range in that academic year
    - computes non-blocking weekly load warning if count > periods_per_week
    - copies academic_year, start_time, end_time into entry
    Audited.
    """
    if not TeachingDay.objects.filter(weekday=weekday, is_teaching=True).exists():
        day_name = TeachingDay.WEEKDAY_NAMES.get(weekday, str(weekday))
        raise ValidationError(f"{day_name} is not an active teaching day.")

    if not period.is_active:
        raise ValidationError("Cannot place entry in an inactive period.")

    if period.kind != PeriodKind.LESSON:
        raise ValidationError("Entries can only be placed in LESSON periods, not BREAK periods.")

    if period.shift_id != section.shift_id:
        raise ValidationError("Period does not belong to the section's shift.")

    if not section.is_active:
        raise ValidationError(f"Section '{section.name}' is inactive.")

    if getattr(section.academic_year, 'is_archived', False):
        raise ValidationError("Cannot schedule entries for an archived academic year.")

    if not GradeLevelSubject.objects.filter(grade_level=section.grade_level, subject=subject).exists():
        raise ValidationError(f"Subject '{subject.name}' is not taught in grade '{section.grade_level.name}'.")

    # Teacher is derived from the active SubjectTeacherAssignment
    assignment = SubjectTeacherAssignment.objects.filter(
        section=section,
        subject=subject,
        is_active=True
    ).select_related('staff').first()

    if not assignment:
        raise ValidationError(
            f"No active subject teacher assigned for '{subject.name}' in section '{section.name}'. "
            f"Please assign a teacher in the Subject Assignments screen first."
        )

    teacher = assignment.staff

    if teacher.status in (StaffStatus.RESIGNED, StaffStatus.TERMINATED):
        raise ValidationError(f"Teacher {teacher.full_name} has left and cannot be scheduled.")

    if not teacher.shifts.filter(pk=section.shift_id).exists():
        raise ValidationError(f"Teacher {teacher.full_name} is not assigned to shift '{section.shift.name}'.")

    warnings = []
    if teacher.status in (StaffStatus.ON_LEAVE, StaffStatus.SUSPENDED):
        warnings.append(f"Teacher {teacher.full_name} is currently {teacher.get_status_display()}.")

    # Transaction with row locks in deterministic order (by Model name, then UUID string)
    items_to_lock = sorted([
        ("Section", str(section.pk), section.pk),
        ("StaffMember", str(teacher.pk), teacher.pk),
    ], key=lambda x: (x[0], x[1]))

    with transaction.atomic():
        for model_name, _, pk in items_to_lock:
            if model_name == "Section":
                Section.objects.select_for_update().get(pk=pk)
            else:
                StaffMember.objects.select_for_update().get(pk=pk)

        # 1. Cell must be empty
        if TimetableEntry.objects.filter(section=section, weekday=weekday, period=period, is_active=True).exists():
            day_name = TeachingDay.WEEKDAY_NAMES.get(weekday, str(weekday))
            raise ValidationError(f"Cell {period.name} on {day_name} already has an active entry.")

        # 2. Teacher must be free at that weekday and time in that academic year (across all shifts!)
        clashes = TimetableEntry.objects.filter(
            staff=teacher,
            academic_year=section.academic_year,
            weekday=weekday,
            is_active=True,
            start_time__lt=period.end_time,
            end_time__gt=period.start_time
        ).select_related('section', 'subject')

        if clashes.exists():
            clash = clashes.first()
            day_name = TeachingDay.WEEKDAY_NAMES.get(weekday, str(weekday))
            raise ValidationError(
                f"Teacher {teacher.full_name} is already teaching {clash.subject.name} in section {clash.section.name} "
                f"at {clash.start_time.strftime('%H:%M')}-{clash.end_time.strftime('%H:%M')} on {day_name}."
            )

        # 3. Create entry
        entry = TimetableEntry(
            section=section,
            subject=subject,
            period=period,
            weekday=weekday,
            staff=teacher,
            academic_year=section.academic_year,
            start_time=period.start_time,
            end_time=period.end_time,
            is_active=True,
            created_by=actor
        )
        entry.full_clean()
        entry.save()

        # 4. Weekly-load warning check
        weekly_load = SubjectWeeklyLoad.objects.filter(
            grade_level=section.grade_level,
            subject=subject,
            is_active=True
        ).first()

        if weekly_load:
            scheduled_count = TimetableEntry.objects.filter(
                section=section,
                subject=subject,
                is_active=True
            ).count()
            if scheduled_count > weekly_load.periods_per_week:
                warnings.append(
                    f"Subject '{subject.name}' is scheduled for {scheduled_count} periods, "
                    f"exceeding the target weekly load of {weekly_load.periods_per_week} periods."
                )

        record_audit_event(
            request=request,
            actor=actor,
            event_type="timetable.entry_placed",
            object_type="TimetableEntry",
            object_id=str(entry.pk),
            metadata={
                "section_id": str(section.pk),
                "section_name": section.name,
                "subject_name": subject.name,
                "teacher_name": teacher.full_name,
                "weekday": weekday,
                "period_name": period.name,
                "start_time": period.start_time.strftime("%H:%M"),
                "end_time": period.end_time.strftime("%H:%M"),
                "warnings": warnings,
            }
        )

    return entry, warnings


def move_entry(
    entry: TimetableEntry,
    new_weekday: int,
    new_period: Period,
    actor=None,
    request=None
) -> tuple[TimetableEntry, List[str]]:
    """
    Moves an entry to a new weekday/period cell.
    Same validations as place_entry. Atomic.
    Audited with old and new cell metadata.
    """
    if not TeachingDay.objects.filter(weekday=new_weekday, is_teaching=True).exists():
        day_name = TeachingDay.WEEKDAY_NAMES.get(new_weekday, str(new_weekday))
        raise ValidationError(f"{day_name} is not an active teaching day.")

    if not new_period.is_active:
        raise ValidationError("Cannot move entry to an inactive period.")

    if new_period.kind != PeriodKind.LESSON:
        raise ValidationError("Entries can only be placed in LESSON periods, not BREAK periods.")

    if new_period.shift_id != entry.section.shift_id:
        raise ValidationError("Period does not belong to the section's shift.")

    teacher = entry.staff
    if teacher.status in (StaffStatus.RESIGNED, StaffStatus.TERMINATED):
        raise ValidationError(f"Teacher {teacher.full_name} has left and cannot be scheduled.")

    warnings = []
    if teacher.status in (StaffStatus.ON_LEAVE, StaffStatus.SUSPENDED):
        warnings.append(f"Teacher {teacher.full_name} is currently {teacher.get_status_display()}.")

    old_cell = {
        "weekday": entry.weekday,
        "period_id": str(entry.period_id),
        "period_name": entry.period.name,
        "start_time": entry.start_time.strftime("%H:%M"),
        "end_time": entry.end_time.strftime("%H:%M"),
    }

    items_to_lock = sorted([
        ("Section", str(entry.section.pk), entry.section.pk),
        ("StaffMember", str(teacher.pk), teacher.pk),
    ], key=lambda x: (x[0], x[1]))

    with transaction.atomic():
        for model_name, _, pk in items_to_lock:
            if model_name == "Section":
                Section.objects.select_for_update().get(pk=pk)
            else:
                StaffMember.objects.select_for_update().get(pk=pk)

        # Check target cell empty (excluding this entry)
        if TimetableEntry.objects.filter(
            section=entry.section,
            weekday=new_weekday,
            period=new_period,
            is_active=True
        ).exclude(pk=entry.pk).exists():
            day_name = TeachingDay.WEEKDAY_NAMES.get(new_weekday, str(new_weekday))
            raise ValidationError(f"Target cell {new_period.name} on {day_name} is already occupied.")

        # Check teacher free (excluding this entry)
        clashes = TimetableEntry.objects.filter(
            staff=teacher,
            academic_year=entry.academic_year,
            weekday=new_weekday,
            is_active=True,
            start_time__lt=new_period.end_time,
            end_time__gt=new_period.start_time
        ).exclude(pk=entry.pk).select_related('section', 'subject')

        if clashes.exists():
            clash = clashes.first()
            day_name = TeachingDay.WEEKDAY_NAMES.get(new_weekday, str(new_weekday))
            raise ValidationError(
                f"Teacher {teacher.full_name} is already teaching {clash.subject.name} in section {clash.section.name} "
                f"at {clash.start_time.strftime('%H:%M')}-{clash.end_time.strftime('%H:%M')} on {day_name}."
            )

        entry.weekday = new_weekday
        entry.period = new_period
        entry.start_time = new_period.start_time
        entry.end_time = new_period.end_time
        entry.full_clean()
        entry.save()

        new_cell = {
            "weekday": entry.weekday,
            "period_id": str(entry.period_id),
            "period_name": entry.period.name,
            "start_time": entry.start_time.strftime("%H:%M"),
            "end_time": entry.end_time.strftime("%H:%M"),
        }

        record_audit_event(
            request=request,
            actor=actor,
            event_type="timetable.entry_moved",
            object_type="TimetableEntry",
            object_id=str(entry.pk),
            metadata={
                "section_id": str(entry.section_id),
                "section_name": entry.section.name,
                "subject_name": entry.subject.name,
                "teacher_name": teacher.full_name,
                "old_cell": old_cell,
                "new_cell": new_cell,
                "warnings": warnings,
            }
        )

    return entry, warnings


def remove_entry(entry: TimetableEntry, actor=None, request=None) -> TimetableEntry:
    """
    Soft-removes a timetable entry by setting is_active=False.
    Audited. History is kept.
    """
    entry.is_active = False
    entry.save()

    record_audit_event(
        request=request,
        actor=actor,
        event_type="timetable.entry_removed",
        object_type="TimetableEntry",
        object_id=str(entry.pk),
        metadata={
            "section_id": str(entry.section_id),
            "section_name": entry.section.name,
            "subject_name": entry.subject.name,
            "teacher_name": entry.staff.full_name if entry.staff else "",
            "weekday": entry.weekday,
            "period_name": entry.period.name if entry.period else "",
        }
    )
    return entry


def clear_section_timetable(section: Section, actor=None, request=None) -> int:
    """
    Deactivates every active entry of the section in one transaction.
    Audited with count.
    """
    with transaction.atomic():
        active_entries = list(TimetableEntry.objects.filter(section=section, is_active=True))
        count = len(active_entries)
        for e in active_entries:
            e.is_active = False
            e.save()

        record_audit_event(
            request=request,
            actor=actor,
            event_type="timetable.section_timetable_cleared",
            object_type="Section",
            object_id=str(section.pk),
            metadata={
                "section_id": str(section.pk),
                "section_name": section.name,
                "cleared_count": count,
            }
        )

    return count


def copy_timetable_from_previous_year(
    source_year: AcademicYear,
    target_year: AcademicYear,
    actor=None,
    confirm: bool = False,
    request=None
) -> Dict[str, Any]:
    """
    Two-phase copy (preview then confirm).
    Matches sections between the years on (grade_level, name, shift).
    Validates each active entry:
    - target weekday is still a teaching day
    - period still exists and is active
    - subject is still taught in the grade
    - subject-teacher assignment exists in target section
    - teacher is ACTIVE and free
    - cell not already occupied in target
    Never overwrites existing target entries.
    Applies atomically with bulk operations that keep history complete.
    Audited.
    """
    teaching_weekdays = set(TeachingDay.objects.filter(is_teaching=True).values_list('weekday', flat=True))

    # Match target sections on (grade_level_id, name, shift_id)
    target_sections = {
        (s.grade_level_id, s.name, s.shift_id): s
        for s in Section.objects.filter(academic_year=target_year, is_active=True).select_related('grade_level', 'shift')
    }

    # Fetch active source entries
    source_entries = list(
        TimetableEntry.objects.filter(
            academic_year=source_year,
            is_active=True
        ).select_related('section', 'subject', 'period', 'period__shift', 'staff')
    )

    # Pre-fetch target assignments
    target_assignments = {
        (a.section_id, a.subject_id): a
        for a in SubjectTeacherAssignment.objects.filter(
            section__academic_year=target_year,
            is_active=True
        ).select_related('staff')
    }

    # Pre-fetch existing target entries and occupied cells
    occupied_cells = set(
        TimetableEntry.objects.filter(
            academic_year=target_year,
            is_active=True
        ).values_list('section_id', 'weekday', 'period_id')
    )

    # Pre-fetch existing teacher bookings in target year: staff_id -> list of (weekday, start_time, end_time)
    teacher_bookings = {}
    for entry in TimetableEntry.objects.filter(academic_year=target_year, is_active=True).values('staff_id', 'weekday', 'start_time', 'end_time'):
        teacher_bookings.setdefault(entry['staff_id'], []).append((entry['weekday'], entry['start_time'], entry['end_time']))

    # Target grade level subjects
    target_gls = set(GradeLevelSubject.objects.values_list('grade_level_id', 'subject_id'))

    # Active target periods: (shift_id, order) -> Period
    target_periods = {
        (p.shift_id, p.order): p
        for p in Period.objects.filter(is_active=True)
    }

    valid_entries_data = []
    invalid_entries_data = []

    for src in source_entries:
        sec_key = (src.section.grade_level_id, src.section.name, src.section.shift_id)
        target_sec = target_sections.get(sec_key)
        if not target_sec:
            invalid_entries_data.append({
                "source_entry_id": str(src.pk),
                "section": src.section.name,
                "subject": src.subject.name,
                "weekday": src.weekday,
                "reason": f"Target section '{src.section.name}' does not exist in target year."
            })
            continue

        if src.weekday not in teaching_weekdays:
            day_name = TeachingDay.WEEKDAY_NAMES.get(src.weekday, str(src.weekday))
            invalid_entries_data.append({
                "source_entry_id": str(src.pk),
                "section": src.section.name,
                "subject": src.subject.name,
                "weekday": src.weekday,
                "reason": f"{day_name} is no longer an active teaching day."
            })
            continue

        target_period = target_periods.get((target_sec.shift_id, src.period.order))
        if not target_period or not target_period.is_active or target_period.kind != PeriodKind.LESSON:
            invalid_entries_data.append({
                "source_entry_id": str(src.pk),
                "section": src.section.name,
                "subject": src.subject.name,
                "weekday": src.weekday,
                "reason": f"Period '{src.period.name}' does not exist or is inactive in target shift."
            })
            continue

        if (target_sec.grade_level_id, src.subject_id) not in target_gls:
            invalid_entries_data.append({
                "source_entry_id": str(src.pk),
                "section": src.section.name,
                "subject": src.subject.name,
                "weekday": src.weekday,
                "reason": f"Subject '{src.subject.name}' is not taught in grade '{target_sec.grade_level.name}'."
            })
            continue

        if (target_sec.id, src.weekday, target_period.id) in occupied_cells:
            invalid_entries_data.append({
                "source_entry_id": str(src.pk),
                "section": src.section.name,
                "subject": src.subject.name,
                "weekday": src.weekday,
                "reason": f"Cell {target_period.name} on {TeachingDay.WEEKDAY_NAMES.get(src.weekday)} is already occupied in target year."
            })
            continue

        asgn = target_assignments.get((target_sec.id, src.subject_id))
        if not asgn:
            invalid_entries_data.append({
                "source_entry_id": str(src.pk),
                "section": src.section.name,
                "subject": src.subject.name,
                "weekday": src.weekday,
                "reason": f"No active teacher assigned for '{src.subject.name}' in target section '{target_sec.name}'."
            })
            continue

        target_teacher = asgn.staff
        if target_teacher.status != StaffStatus.ACTIVE:
            invalid_entries_data.append({
                "source_entry_id": str(src.pk),
                "section": src.section.name,
                "subject": src.subject.name,
                "weekday": src.weekday,
                "reason": f"Target teacher {target_teacher.full_name} is not active ({target_teacher.get_status_display()})."
            })
            continue

        # Check teacher clashing at that time
        p_start = target_period.start_time
        p_end = target_period.end_time
        teacher_clash = False
        for b_w, b_s, b_e in teacher_bookings.get(target_teacher.id, []):
            if b_w == src.weekday and (b_s < p_end and b_e > p_start):
                teacher_clash = True
                break

        if teacher_clash:
            invalid_entries_data.append({
                "source_entry_id": str(src.pk),
                "section": src.section.name,
                "subject": src.subject.name,
                "weekday": src.weekday,
                "reason": f"Target teacher {target_teacher.full_name} has a scheduling conflict at this time."
            })
            continue

        # Add to occupied cells and teacher bookings to prevent internal batch collisions
        occupied_cells.add((target_sec.id, src.weekday, target_period.id))
        teacher_bookings.setdefault(target_teacher.id, []).append((src.weekday, p_start, p_end))

        valid_entries_data.append({
            "source_entry_id": str(src.pk),
            "target_section": target_sec,
            "target_period": target_period,
            "subject": src.subject,
            "weekday": src.weekday,
            "teacher": target_teacher,
            "start_time": p_start,
            "end_time": p_end,
        })

    if confirm and valid_entries_data:
        with transaction.atomic():
            entries_to_create = [
                TimetableEntry(
                    section=item["target_section"],
                    subject=item["subject"],
                    period=item["target_period"],
                    weekday=item["weekday"],
                    staff=item["teacher"],
                    academic_year=target_year,
                    start_time=item["start_time"],
                    end_time=item["end_time"],
                    is_active=True,
                    created_by=actor
                )
                for item in valid_entries_data
            ]
            bulk_create_with_history(entries_to_create, TimetableEntry, batch_size=500)

            record_audit_event(
                request=request,
                actor=actor,
                event_type="timetable.timetable_copied",
                object_type="AcademicYear",
                object_id=str(target_year.pk),
                metadata={
                    "source_year_id": str(source_year.pk),
                    "source_year_name": source_year.name,
                    "target_year_id": str(target_year.pk),
                    "target_year_name": target_year.name,
                    "copied_count": len(entries_to_create),
                    "skipped_count": len(invalid_entries_data),
                }
            )

    return {
        "can_copy_count": len(valid_entries_data),
        "cannot_copy_count": len(invalid_entries_data),
        "valid_entries": [
            {
                "section": item["target_section"].name,
                "subject": item["subject"].name,
                "weekday": item["weekday"],
                "period": item["target_period"].name,
                "teacher": item["teacher"].full_name,
            }
            for item in valid_entries_data
        ],
        "invalid_entries": invalid_entries_data,
    }

