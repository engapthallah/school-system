from datetime import datetime
from typing import Dict, Any, Optional, List
from zoneinfo import ZoneInfo
from django.db.models import Count, Q
from django.utils import timezone

from apps.academics.models import AcademicYear, Shift, Section, GradeLevelSubject, GradeLevel, Subject
from apps.staff.models import SubjectTeacherAssignment, StaffMember, StaffStatus, PositionCategory
from apps.timetable.models import TeachingDay, Period, PeriodKind, SubjectWeeklyLoad, TimetableEntry


def get_setup_checklist(academic_year: Optional[AcademicYear] = None) -> Dict[str, Any]:
    """
    Reports timetable setup readiness steps with real data:
    (1) teaching days set
    (2) shift times set
    (3) periods created for each active shift
    (4) subject weekly loads defined (optional step)
    (5) subject teachers assigned (counts of unassigned section-subjects)
    (6) timetables built (sections with and without entries)
    """
    if academic_year is None:
        academic_year = AcademicYear.objects.filter(is_current=True).first()
        if not academic_year:
            academic_year = AcademicYear.objects.order_by('-start_date').first()

    # Step 1: Teaching days set
    teaching_days = TeachingDay.objects.filter(is_teaching=True).order_by('weekday')
    teaching_days_count = teaching_days.count()
    teaching_days_step = {
        "status": "complete" if teaching_days_count > 0 else "incomplete",
        "count": teaching_days_count,
        "days": [td.name for td in teaching_days],
        "message": f"{teaching_days_count} teaching day(s) configured" if teaching_days_count > 0 else "No teaching days configured.",
    }

    # Step 2: Shift times set
    active_shifts = Shift.objects.filter(is_active=True).order_by('order')
    total_shifts_count = active_shifts.count()
    shifts_with_times = []
    shifts_missing_times = []
    for s in active_shifts:
        if s.start_time and s.end_time:
            shifts_with_times.append(s)
        else:
            shifts_missing_times.append(s)

    shift_times_step = {
        "status": "complete" if total_shifts_count > 0 and len(shifts_missing_times) == 0 else "incomplete",
        "total_shifts": total_shifts_count,
        "configured_shifts": len(shifts_with_times),
        "missing_shifts": [s.name for s in shifts_missing_times],
        "message": f"All {total_shifts_count} active shifts have times configured" if (total_shifts_count > 0 and len(shifts_missing_times) == 0) else f"{len(shifts_missing_times)} active shift(s) missing start/end times.",
    }

    # Step 3: Periods created for each active shift
    periods_by_shift = {}
    shifts_without_periods = []
    shifts_with_periods = []
    for s in active_shifts:
        p_count = Period.objects.filter(shift=s, is_active=True).count()
        periods_by_shift[s.name] = p_count
        if p_count > 0:
            shifts_with_periods.append(s.name)
        else:
            shifts_without_periods.append(s.name)

    periods_step = {
        "status": "complete" if total_shifts_count > 0 and len(shifts_without_periods) == 0 else "incomplete",
        "total_shifts": total_shifts_count,
        "shifts_with_periods": shifts_with_periods,
        "shifts_without_periods": shifts_without_periods,
        "periods_by_shift": periods_by_shift,
        "message": f"Periods defined for all {len(shifts_with_periods)} shifts" if (total_shifts_count > 0 and len(shifts_without_periods) == 0) else f"{len(shifts_without_periods)} shift(s) do not have periods configured.",
    }

    # Step 4: Subject weekly loads defined (optional step)
    total_grade_subjects = GradeLevelSubject.objects.count()
    defined_loads_count = SubjectWeeklyLoad.objects.filter(is_active=True).count()
    weekly_loads_step = {
        "status": "complete" if defined_loads_count >= total_grade_subjects and total_grade_subjects > 0 else ("partial" if defined_loads_count > 0 else "incomplete"),
        "total_grade_subjects": total_grade_subjects,
        "defined_loads_count": defined_loads_count,
        "is_optional": True,
        "message": f"{defined_loads_count} of {total_grade_subjects} subject weekly loads configured" if total_grade_subjects > 0 else "No grade level subjects defined.",
    }

    # Step 5: Subject teachers assigned (unassigned section-subjects)
    active_sections = []
    if academic_year:
        active_sections = list(Section.objects.filter(academic_year=academic_year, is_active=True).select_related('grade_level', 'shift'))

    total_section_subjects = 0
    assigned_count = 0
    unassigned_count = 0

    if active_sections:
        # Pre-fetch grade level subjects
        gl_subjects = {}
        for gls in GradeLevelSubject.objects.select_related('grade_level', 'subject'):
            gl_subjects.setdefault(gls.grade_level_id, []).append(gls.subject_id)

        # Pre-fetch active assignments
        active_assignments = set(
            SubjectTeacherAssignment.objects.filter(
                section__in=active_sections,
                is_active=True
            ).values_list('section_id', 'subject_id')
        )

        for sec in active_sections:
            subj_ids = gl_subjects.get(sec.grade_level_id, [])
            for s_id in subj_ids:
                total_section_subjects += 1
                if (sec.id, s_id) in active_assignments:
                    assigned_count += 1
                else:
                    unassigned_count += 1

    assignments_step = {
        "status": "complete" if total_section_subjects > 0 and unassigned_count == 0 else ("partial" if assigned_count > 0 else "incomplete"),
        "total_section_subjects": total_section_subjects,
        "assigned_count": assigned_count,
        "unassigned_count": unassigned_count,
        "message": f"All {assigned_count} section-subjects assigned to teachers" if (total_section_subjects > 0 and unassigned_count == 0) else f"{unassigned_count} section-subjects still need a teacher assigned.",
    }

    # Step 6: Timetables built (sections with and without entries)
    sections_with_entries = 0
    sections_without_entries = 0
    if active_sections:
        entry_section_ids = set(
            TimetableEntry.objects.filter(
                section__in=active_sections,
                is_active=True
            ).values_list('section_id', flat=True).distinct()
        )
        for sec in active_sections:
            if sec.id in entry_section_ids:
                sections_with_entries += 1
            else:
                sections_without_entries += 1

    total_sections_count = len(active_sections)
    timetables_step = {
        "status": "complete" if total_sections_count > 0 and sections_without_entries == 0 else ("partial" if sections_with_entries > 0 else "incomplete"),
        "total_sections": total_sections_count,
        "sections_with_entries": sections_with_entries,
        "sections_without_entries": sections_without_entries,
        "message": f"All {total_sections_count} sections have timetables built" if (total_sections_count > 0 and sections_without_entries == 0) else f"{sections_without_entries} of {total_sections_count} sections have no timetable entries yet.",
    }

    # Overall readiness
    ready_to_build = (
        teaching_days_step["status"] == "complete" and
        shift_times_step["status"] == "complete" and
        periods_step["status"] == "complete" and
        total_sections_count > 0
    )

    return {
        "academic_year": academic_year,
        "ready_to_build": ready_to_build,
        "steps": {
            "teaching_days": teaching_days_step,
            "shift_times": shift_times_step,
            "periods": periods_step,
            "weekly_loads": weekly_loads_step,
            "assignments": assignments_step,
            "timetables": timetables_step,
        }
    }


def get_section_grid(section: Section) -> Dict[str, Any]:
    """
    Returns the timetable grid for a section in constant number of queries (3 queries):
    - teaching days
    - active periods for the section's shift (ordered)
    - active timetable entries for the section
    """
    teaching_days = list(TeachingDay.objects.filter(is_teaching=True).order_by('weekday'))
    periods = list(Period.objects.filter(shift=section.shift, is_active=True).order_by('order'))
    entries = list(
        TimetableEntry.objects.filter(section=section, is_active=True)
        .select_related('subject', 'staff')
    )

    entries_map = {(e.weekday, e.period_id): e for e in entries}

    grid_rows = []
    for period in periods:
        cells = {}
        day_cells = []
        for td in teaching_days:
            entry = entries_map.get((td.weekday, period.id))
            cells[td.weekday] = entry
            day_cells.append({"day": td, "entry": entry})
        grid_rows.append({
            "period": period,
            "cells": cells,
            "day_cells": day_cells,
        })

    return {
        "section": section,
        "teaching_days": teaching_days,
        "periods": periods,
        "grid_rows": grid_rows,
        "entries_map": entries_map,
        "total_entries": len(entries),
    }


def get_teacher_timetable(staff: StaffMember, academic_year: Optional[AcademicYear] = None) -> Dict[str, Any]:
    """
    Returns the timetable for a staff member across all shifts for an academic year (constant queries).
    """
    if academic_year is None:
        academic_year = AcademicYear.objects.filter(is_current=True).first()
        if not academic_year:
            academic_year = AcademicYear.objects.order_by('-start_date').first()

    teaching_days = list(TeachingDay.objects.filter(is_teaching=True).order_by('weekday'))
    entries = list(
        TimetableEntry.objects.filter(
            staff=staff,
            academic_year=academic_year,
            is_active=True
        )
        .select_related('section', 'subject', 'period', 'period__shift')
        .order_by('weekday', 'start_time')
    )

    day_entries: Dict[int, List[TimetableEntry]] = {td.weekday: [] for td in teaching_days}
    for e in entries:
        if e.weekday in day_entries:
            day_entries[e.weekday].append(e)

    days_with_entries = [{"day": td, "entries": day_entries[td.weekday]} for td in teaching_days]

    return {
        "staff": staff,
        "academic_year": academic_year,
        "teaching_days": teaching_days,
        "day_entries": day_entries,
        "days_with_entries": days_with_entries,
        "entries": entries,
        "total_periods": len(entries),
    }


def get_teacher_today_schedule(staff: StaffMember, reference_dt: Optional[datetime] = None) -> Dict[str, Any]:
    """
    Returns the teacher's schedule for today computed in the project timezone Africa/Mogadishu (constant queries).
    Empty on a non-teaching day.
    """
    mogadishu_tz = ZoneInfo("Africa/Mogadishu")
    if reference_dt:
        now_local = reference_dt.astimezone(mogadishu_tz)
    else:
        now_local = timezone.now().astimezone(mogadishu_tz)

    today_weekday = now_local.weekday()

    teaching_day = TeachingDay.objects.filter(weekday=today_weekday, is_teaching=True).first()
    if not teaching_day:
        return {
            "date": now_local.date(),
            "weekday": today_weekday,
            "weekday_name": TeachingDay.WEEKDAY_NAMES.get(today_weekday, str(today_weekday)),
            "is_teaching_day": False,
            "lessons": [],
            "total_lessons": 0,
        }

    lessons = list(
        TimetableEntry.objects.filter(
            staff=staff,
            academic_year__is_current=True,
            weekday=today_weekday,
            is_active=True
        )
        .select_related('section', 'subject', 'period', 'period__shift')
        .order_by('start_time')
    )

    return {
        "date": now_local.date(),
        "weekday": today_weekday,
        "weekday_name": teaching_day.name,
        "is_teaching_day": True,
        "lessons": lessons,
        "total_lessons": len(lessons),
    }


def get_section_completeness(section: Section) -> Dict[str, Any]:
    """
    Calculates completeness for a section (constant queries):
    - scheduled periods per subject vs periods_per_week
    - empty lesson periods count
    - over-schedule warnings
    """
    gl_subjects = list(
        GradeLevelSubject.objects.filter(grade_level=section.grade_level)
        .select_related('subject')
    )
    weekly_loads = {
        l.subject_id: l.periods_per_week
        for l in SubjectWeeklyLoad.objects.filter(grade_level=section.grade_level, is_active=True)
    }
    teaching_days_count = TeachingDay.objects.filter(is_teaching=True).count()
    lesson_periods_count = Period.objects.filter(
        shift=section.shift,
        kind=PeriodKind.LESSON,
        is_active=True
    ).count()

    scheduled_counts = {
        item['subject_id']: item['count']
        for item in TimetableEntry.objects.filter(section=section, is_active=True)
        .values('subject_id')
        .annotate(count=Count('id'))
    }

    subjects_summary = []
    total_scheduled = 0
    total_required = 0
    has_over_schedule = False

    for gls in gl_subjects:
        subj = gls.subject
        required = weekly_loads.get(subj.id)
        scheduled = scheduled_counts.get(subj.id, 0)
        total_scheduled += scheduled
        if required is not None:
            total_required += required

        is_over = required is not None and scheduled > required
        if is_over:
            has_over_schedule = True

        subjects_summary.append({
            "subject": subj,
            "required_periods": required,
            "scheduled_periods": scheduled,
            "is_complete": required is not None and scheduled == required,
            "is_over": is_over,
            "is_under": required is not None and scheduled < required,
        })

    total_available_lesson_slots = teaching_days_count * lesson_periods_count
    empty_lesson_slots = max(0, total_available_lesson_slots - total_scheduled)

    return {
        "section": section,
        "teaching_days_count": teaching_days_count,
        "lesson_periods_count": lesson_periods_count,
        "total_available_lesson_slots": total_available_lesson_slots,
        "total_scheduled": total_scheduled,
        "total_required": total_required,
        "empty_lesson_slots": empty_lesson_slots,
        "subjects_summary": subjects_summary,
        "has_over_schedule": has_over_schedule,
        "is_complete": empty_lesson_slots == 0 and not has_over_schedule,
    }


def get_teacher_weekly_load(academic_year: Optional[AcademicYear] = None) -> List[Dict[str, Any]]:
    """
    Returns weekly teaching workload for all active teachers in academic_year (constant queries).
    Includes total periods and shift breakdown.
    """
    if academic_year is None:
        academic_year = AcademicYear.objects.filter(is_current=True).first()
        if not academic_year:
            academic_year = AcademicYear.objects.order_by('-start_date').first()

    teachers = list(
        StaffMember.objects.filter(
            position__category=PositionCategory.TEACHING,
            status=StaffStatus.ACTIVE
        )
        .select_related('position')
        .prefetch_related('shifts')
        .order_by('first_name', 'last_name')
    )

    if not academic_year or not teachers:
        return []

    # Aggregate entries by (staff_id, period__shift_id, period__shift__name)
    raw_counts = (
        TimetableEntry.objects.filter(
            academic_year=academic_year,
            is_active=True
        )
        .values('staff_id', 'period__shift_id', 'period__shift__name')
        .annotate(count=Count('id'))
    )

    teacher_shift_counts: Dict[Any, Dict[str, int]] = {}
    teacher_total_counts: Dict[Any, int] = {}
    for row in raw_counts:
        s_id = row['staff_id']
        shift_name = row['period__shift__name'] or "Unknown Shift"
        cnt = row['count']
        teacher_shift_counts.setdefault(s_id, {})[shift_name] = cnt
        teacher_total_counts[s_id] = teacher_total_counts.get(s_id, 0) + cnt

    result = []
    for teacher in teachers:
        total = teacher_total_counts.get(teacher.id, 0)
        shifts_breakdown = teacher_shift_counts.get(teacher.id, {})
        result.append({
            "teacher": teacher,
            "total_periods": total,
            "shifts_breakdown": shifts_breakdown,
            "assigned_shifts": [s.name for s in teacher.shifts.all()],
        })

    return result


def get_entries_needing_attention(academic_year: Optional[AcademicYear] = None) -> List[Dict[str, Any]]:
    """
    Returns active timetable entries that need attention (constant queries):
    - no active subject teacher assignment exists
    - stored teacher differs from active assignment
    - teacher is not ACTIVE
    """
    if academic_year is None:
        academic_year = AcademicYear.objects.filter(is_current=True).first()
        if not academic_year:
            academic_year = AcademicYear.objects.order_by('-start_date').first()

    if not academic_year:
        return []

    active_entries = list(
        TimetableEntry.objects.filter(
            academic_year=academic_year,
            is_active=True
        )
        .select_related('section', 'subject', 'staff', 'period', 'period__shift')
        .order_by('section__name', 'weekday', 'start_time')
    )

    active_assignments = {
        (a.section_id, a.subject_id): a
        for a in SubjectTeacherAssignment.objects.filter(
            section__academic_year=academic_year,
            is_active=True
        ).select_related('staff')
    }

    issues = []
    for entry in active_entries:
        asgn = active_assignments.get((entry.section_id, entry.subject_id))
        reasons = []

        if not asgn:
            reasons.append("No active subject teacher assigned for this section and subject.")
        else:
            if asgn.staff_id != entry.staff_id:
                reasons.append(
                    f"Stored teacher is {entry.staff.full_name}, but current active assignment is {asgn.staff.full_name}."
                )

        if entry.staff.status != StaffStatus.ACTIVE:
            reasons.append(
                f"Assigned teacher {entry.staff.full_name} is {entry.staff.get_status_display()}."
            )

        if reasons:
            issues.append({
                "entry": entry,
                "section": entry.section,
                "subject": entry.subject,
                "weekday": entry.weekday,
                "weekday_name": TeachingDay.WEEKDAY_NAMES.get(entry.weekday, str(entry.weekday)),
                "period": entry.period,
                "current_teacher": entry.staff,
                "assigned_teacher": asgn.staff if asgn else None,
                "reasons": reasons,
            })

    return issues

