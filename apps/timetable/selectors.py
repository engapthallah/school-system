from typing import Dict, Any, Optional, List
from django.db.models import Count, Q
from django.utils import timezone

from apps.academics.models import AcademicYear, Shift, Section, GradeLevelSubject, GradeLevel, Subject
from apps.staff.models import SubjectTeacherAssignment
from apps.timetable.models import TeachingDay, Period, SubjectWeeklyLoad, TimetableEntry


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
