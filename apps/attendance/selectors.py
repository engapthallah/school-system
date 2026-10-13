import datetime
from collections import defaultdict
from typing import List, Optional, Set, Dict, Any
from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.accounts.permissions import RoleCode
from apps.academics.models import Section
from apps.attendance.models import (
    SchoolClosure,
    AttendanceSession,
    AttendanceRecord,
    AttendanceStatus,
    SessionStatus,
)
from apps.core.clock import get_today
from apps.staff.models import ClassTeacherAssignment, SubjectTeacherAssignment, StaffMember
from apps.students.models import Enrollment, Student
from apps.timetable.models import TeachingDay


class RosterItem:
    """Represents a student entry in the section roster for an attendance day."""
    def __init__(self, student: Student, record: Optional[AttendanceRecord] = None, can_view_notes: bool = False):
        self.student = student
        self.student_id = student.id
        self.first_name = student.first_name
        self.last_name = student.last_name
        self.preferred_name = student.preferred_name or ''
        self.full_name = student.get_full_name()
        self.admission_number = student.admission_number or ''
        self.photo = student.photo
        self.record = record
        self.record_id = record.id if record else None
        self.status = record.status if record else None
        self.note = (record.note if record else '') if can_view_notes else ''

    @property
    def id(self):
        return self.record_id

    def __getitem__(self, key: str):
        return getattr(self, key)

    def get(self, key: str, default: Any = None):
        return getattr(self, key, default)


def user_can_view_attendance_notes(user, section: Section, date: datetime.date) -> bool:
    """Enforce Section 2.11:

    Notes may contain sensitive health information. Notes are visible to
    the class teacher of the section, Admin and Head Teacher only; Registrar
    and subject teachers see statuses only.
    """
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True

    roles = set(user.roles.values_list('code', flat=True))
    if RoleCode.ADMIN in roles or RoleCode.HEAD_TEACHER in roles:
        return True

    # Check if active class teacher on that date
    return ClassTeacherAssignment.objects.filter(
        section=section,
        staff__user=user,
        is_active=True,
        start_date__lte=date
    ).filter(
        models.Q(end_date__isnull=True) | models.Q(end_date__gte=date)
    ).exists()


def validate_attendance_date(section: Section, date: datetime.date) -> tuple[bool, Optional[str]]:
    """Validate whether attendance can be taken for a section on a given date per 2.3:

    - Date is not in the future
    - Date lies within the section's academic year (start_date to end_date)
    - Date is a TEACHING day (apps/timetable TeachingDay.is_teaching)
    - Date is not covered by a SchoolClosure that applies to the section's shift (or all shifts)
    """
    today = get_today()
    if date > today:
        return False, f"Attendance cannot be taken for future date {date} (today is {today})."

    year = section.academic_year
    if date < year.start_date or date > year.end_date:
        return False, f"Date {date} is outside academic year '{year.name}' ({year.start_date} to {year.end_date})."

    # Weekday teaching check
    is_teaching = TeachingDay.objects.filter(weekday=date.weekday(), is_teaching=True).exists()
    if not is_teaching:
        day_name = TeachingDay.WEEKDAY_NAMES.get(date.weekday(), str(date.weekday()))
        return False, f"{date} ({day_name}) is not a designated teaching day."

    # School closure check
    closure = SchoolClosure.objects.filter(
        is_active=True,
        start_date__lte=date,
        end_date__gte=date
    ).filter(
        models.Q(shift__isnull=True) | models.Q(shift=section.shift)
    ).first()
    if closure:
        shift_desc = f"shift '{closure.shift.name}'" if closure.shift else "all shifts"
        return False, f"School is closed from {closure.start_date} to {closure.end_date} for {shift_desc}: {closure.reason}."

    return True, None


def expected_dates(section: Section, start: Optional[datetime.date] = None, end: Optional[datetime.date] = None) -> List[datetime.date]:
    """Calculate expected teaching dates for a section per Section 2.8:

    Every date from the later of the academic year start and the section's
    first enrollment date, up to today (or the year end if earlier), on which
    the weekday is a teaching day and no closure applies to the section's shift.
    """
    first_enrollment_date = Enrollment.objects.filter(
        section=section
    ).exclude(
        status='CANCELLED'
    ).order_by('start_date').values_list('start_date', flat=True).first()

    if not first_enrollment_date:
        return []

    year = section.academic_year
    effective_start = max(year.start_date, first_enrollment_date)
    today = get_today()
    effective_end = min(today, year.end_date)

    if start:
        effective_start = max(effective_start, start)
    if end:
        effective_end = min(effective_end, end)

    effective_start = max(effective_start, year.start_date)
    effective_end = min(effective_end, today, year.end_date)

    if effective_start > effective_end:
        return []

    # Fetch teaching weekdays in one query
    teaching_weekdays = set(
        TeachingDay.objects.filter(is_teaching=True).values_list('weekday', flat=True)
    )
    if not teaching_weekdays:
        return []

    # Fetch active closures for this section's shift or all shifts in the date range in one query
    closures = SchoolClosure.objects.filter(
        is_active=True,
        start_date__lte=effective_end,
        end_date__gte=effective_start
    ).filter(
        models.Q(shift__isnull=True) | models.Q(shift=section.shift)
    )

    closed_dates: Set[datetime.date] = set()
    for closure in closures:
        c_start = max(closure.start_date, effective_start)
        c_end = min(closure.end_date, effective_end)
        cur = c_start
        while cur <= c_end:
            closed_dates.add(cur)
            cur += datetime.timedelta(days=1)

    result = []
    cur = effective_start
    while cur <= effective_end:
        if cur.weekday() in teaching_weekdays and cur not in closed_dates:
            result.append(cur)
        cur += datetime.timedelta(days=1)

    return result


def roster_for(section: Section, date: datetime.date, requesting_user=None) -> List[RosterItem]:
    """Retrieve the roster for a section on a specific date per Section 2.5 and 5.1.

    Returns students enrolled on that date (not cancelled, not archived, not applicant).
    If an AttendanceSession exists for (section, date), attaches current status.
    Enforces Section 2.11: note is only retrieved and populated if requesting_user
    is class teacher of section on date, Admin, or Head Teacher.
    """
    can_view_notes = user_can_view_attendance_notes(requesting_user, section, date)

    # 1. Fetch active enrollments covering date
    enrollments = Enrollment.objects.filter(
        section=section,
        start_date__lte=date
    ).filter(
        models.Q(end_date__isnull=True) | models.Q(end_date__gte=date)
    ).exclude(
        status='CANCELLED'
    ).filter(
        student__is_archived=False
    ).exclude(
        student__status='APPLICANT'
    ).select_related('student').order_by('student__last_name', 'student__first_name')

    students = [e.student for e in enrollments]
    student_map = {s.id: s for s in students}

    # 2. Check if a session already exists for this date
    session = AttendanceSession.objects.filter(section=section, date=date).first()
    records_map: Dict[str, AttendanceRecord] = {}

    if session:
        # Enforce field exclusion at query level
        if can_view_notes:
            record_qs = AttendanceRecord.objects.filter(session=session).select_related('student').only(
                'id', 'session_id', 'student_id', 'status', 'note', 'marked_by_id', 'marked_at'
            )
        else:
            record_qs = AttendanceRecord.objects.filter(session=session).select_related('student').only(
                'id', 'session_id', 'student_id', 'status', 'marked_by_id', 'marked_at'
            )

        for rec in record_qs:
            records_map[str(rec.student_id)] = rec
            # Ensure students with records in this session are in the roster even if enrollment changed later
            if rec.student_id not in student_map:
                students.append(rec.student)
                student_map[rec.student_id] = rec.student

        # Re-sort to maintain alphabetical order
        students.sort(key=lambda s: (s.last_name or '', s.first_name or ''))

    roster = []
    for s in students:
        rec = records_map.get(str(s.id))
        roster.append(RosterItem(student=s, record=rec, can_view_notes=can_view_notes))

    return roster


def section_day_view(section: Section, date: datetime.date, requesting_user=None) -> Dict[str, Any]:
    """Retrieve session state, counts, and records for a section on a given date per Section 5.2."""
    is_teaching = TeachingDay.objects.filter(weekday=date.weekday(), is_teaching=True).exists()
    closure = SchoolClosure.objects.filter(
        is_active=True,
        start_date__lte=date,
        end_date__gte=date
    ).filter(
        models.Q(shift__isnull=True) | models.Q(shift=section.shift)
    ).first()

    session = AttendanceSession.objects.filter(
        section=section,
        date=date
    ).select_related('taken_by_staff', 'submitted_by').first()

    cta = ClassTeacherAssignment.objects.filter(
        section=section,
        is_active=True,
        start_date__lte=date
    ).filter(
        models.Q(end_date__isnull=True) | models.Q(end_date__gte=date)
    ).select_related('staff').first()
    class_teacher = cta.staff if cta else None

    if not is_teaching:
        state = 'NOT_TEACHING_DAY'
    elif closure:
        state = 'CLOSED'
    elif not session:
        state = 'NOT_STARTED' if class_teacher else 'NO_CLASS_TEACHER'
    else:
        state = 'LOCKED' if session.status == SessionStatus.LOCKED else ('SUBMITTED' if session.status == SessionStatus.SUBMITTED else 'DRAFT')

    roster = roster_for(section, date, requesting_user=requesting_user)

    if session:
        roster_count = session.roster_count
        present_count = session.present_count
        absent_count = session.absent_count
        late_count = session.late_count
        excused_count = session.excused_count
    else:
        roster_count = len(roster)
        present_count = 0
        absent_count = 0
        late_count = 0
        excused_count = 0

    tot_marked = present_count + late_count + absent_count + excused_count
    present_pct = round(((present_count + late_count) / tot_marked) * 100, 1) if (session and session.status in (SessionStatus.SUBMITTED, SessionStatus.LOCKED) and tot_marked > 0) else None

    return {
        'section': section,
        'date': date,
        'session': session,
        'state': state,
        'class_teacher': class_teacher,
        'closure': closure,
        'counts': {
            'roster_count': roster_count,
            'present_count': present_count,
            'absent_count': absent_count,
            'late_count': late_count,
            'excused_count': excused_count,
            'present_percentage': present_pct,
        },
        'records': roster,
    }


def school_day_dashboard(date: datetime.date, shift=None) -> Dict[str, Any]:
    """Retrieve school day dashboard overview per Section 5.3.

    Calculates per-section status, counts, totals per grade, totals per shift,
    and missing attendance sections in a small constant number of queries.
    """
    is_teaching = TeachingDay.objects.filter(weekday=date.weekday(), is_teaching=True).exists()
    closures = list(SchoolClosure.objects.filter(
        is_active=True,
        start_date__lte=date,
        end_date__gte=date
    ).select_related('shift'))
    all_shifts_closed = any(c.shift is None for c in closures)
    closed_shift_ids = {c.shift_id for c in closures if c.shift_id is not None}

    sections_qs = Section.objects.filter(
        is_active=True,
        academic_year__start_date__lte=date,
        academic_year__end_date__gte=date
    ).select_related('grade_level', 'shift', 'academic_year')
    if shift:
        sections_qs = sections_qs.filter(shift=shift)
    sections = list(sections_qs.order_by('grade_level__order', 'name'))

    ctas = list(ClassTeacherAssignment.objects.filter(
        is_active=True,
        start_date__lte=date
    ).filter(models.Q(end_date__isnull=True) | models.Q(end_date__gte=date)).select_related('staff'))
    ct_by_section_id = {cta.section_id: cta.staff for cta in ctas}

    sessions = list(AttendanceSession.objects.filter(
        date=date,
        section__in=sections
    ).select_related('taken_by_staff', 'submitted_by'))
    session_by_section_id = {s.section_id: s for s in sessions}

    section_items = []
    missing_sections = []

    total_expected_sections = 0
    total_submitted_sections = 0
    total_draft_sections = 0
    total_missing_sections = 0

    school_roster = 0
    school_present = 0
    school_absent = 0
    school_late = 0
    school_excused = 0

    grade_totals: Dict[str, Dict[str, Any]] = {}
    shift_totals: Dict[str, Dict[str, Any]] = {}

    for sec in sections:
        ct = ct_by_section_id.get(sec.id)
        session = session_by_section_id.get(sec.id)
        is_closed = all_shifts_closed or (sec.shift_id in closed_shift_ids)

        if not is_teaching:
            state = 'NOT_TEACHING_DAY'
        elif is_closed:
            state = 'CLOSED'
        elif not session:
            state = 'NOT_STARTED' if ct else 'NO_CLASS_TEACHER'
        else:
            state = 'LOCKED' if session.status == SessionStatus.LOCKED else ('SUBMITTED' if session.status == SessionStatus.SUBMITTED else 'DRAFT')

        if session:
            r_count = session.roster_count
            p_count = session.present_count
            a_count = session.absent_count
            l_count = session.late_count
            e_count = session.excused_count
        else:
            r_count = 0
            p_count = 0
            a_count = 0
            l_count = 0
            e_count = 0

        tot_marked = p_count + l_count + a_count + e_count
        present_pct = round(((p_count + l_count) / tot_marked) * 100, 1) if (session and session.status in (SessionStatus.SUBMITTED, SessionStatus.LOCKED) and tot_marked > 0) else None

        sec_data = {
            'section': sec,
            'class_teacher': ct,
            'state': state,
            'session': session,
            'roster_count': r_count,
            'present_count': p_count,
            'absent_count': a_count,
            'late_count': l_count,
            'excused_count': e_count,
            'present_percentage': present_pct,
        }
        section_items.append(sec_data)

        # Track expected / missing
        if is_teaching and not is_closed:
            total_expected_sections += 1
            if state in ('SUBMITTED', 'LOCKED'):
                total_submitted_sections += 1
                school_roster += r_count
                school_present += p_count
                school_absent += a_count
                school_late += l_count
                school_excused += e_count
            elif state == 'DRAFT':
                total_draft_sections += 1
                total_missing_sections += 1
                missing_sections.append(sec_data)
            else:
                total_missing_sections += 1
                missing_sections.append(sec_data)

        # Per grade grouping
        grade_key = str(sec.grade_level_id)
        if grade_key not in grade_totals:
            grade_totals[grade_key] = {
                'grade_level': sec.grade_level,
                'sections_count': 0,
                'submitted_count': 0,
                'present_count': 0,
                'late_count': 0,
                'absent_count': 0,
                'excused_count': 0,
                'roster_count': 0,
            }
        gt = grade_totals[grade_key]
        gt['sections_count'] += 1
        if state in ('SUBMITTED', 'LOCKED'):
            gt['submitted_count'] += 1
            gt['present_count'] += p_count
            gt['late_count'] += l_count
            gt['absent_count'] += a_count
            gt['excused_count'] += e_count
            gt['roster_count'] += r_count

        # Per shift grouping
        shift_key = str(sec.shift_id)
        if shift_key not in shift_totals:
            shift_totals[shift_key] = {
                'shift': sec.shift,
                'sections_count': 0,
                'submitted_count': 0,
                'present_count': 0,
                'late_count': 0,
                'absent_count': 0,
                'excused_count': 0,
                'roster_count': 0,
            }
        st = shift_totals[shift_key]
        st['sections_count'] += 1
        if state in ('SUBMITTED', 'LOCKED'):
            st['submitted_count'] += 1
            st['present_count'] += p_count
            st['late_count'] += l_count
            st['absent_count'] += a_count
            st['excused_count'] += e_count
            st['roster_count'] += r_count

    # Calculate percentages for grade and shift totals
    for gt in grade_totals.values():
        tot = gt['present_count'] + gt['late_count'] + gt['absent_count'] + gt['excused_count']
        gt['present_percentage'] = round(((gt['present_count'] + gt['late_count']) / tot) * 100, 1) if tot > 0 else None

    for st in shift_totals.values():
        tot = st['present_count'] + st['late_count'] + st['absent_count'] + st['excused_count']
        st['present_percentage'] = round(((st['present_count'] + st['late_count']) / tot) * 100, 1) if tot > 0 else None

    tot_school = school_present + school_late + school_absent + school_excused
    school_pct = round(((school_present + school_late) / tot_school) * 100, 1) if tot_school > 0 else None

    return {
        'date': date,
        'is_teaching_day': is_teaching,
        'all_shifts_closed': all_shifts_closed,
        'closures': closures,
        'sections': section_items,
        'missing_sections': missing_sections,
        'summary': {
            'expected_sections_count': total_expected_sections,
            'submitted_sections_count': total_submitted_sections,
            'draft_sections_count': total_draft_sections,
            'missing_sections_count': total_missing_sections,
            'school_present_percentage': school_pct,
            'total_present': school_present,
            'total_late': school_late,
            'total_absent': school_absent,
            'total_excused': school_excused,
            'total_roster': school_roster,
        },
        'totals_by_grade': list(grade_totals.values()),
        'totals_by_shift': list(shift_totals.values()),
    }


def teacher_today(staff: StaffMember, date: datetime.date) -> Dict[str, Any]:
    """Retrieve sections the staff member is class or subject teacher of today per Section 5.4."""
    is_teaching = TeachingDay.objects.filter(weekday=date.weekday(), is_teaching=True).exists()

    # Active class teacher assignments
    ctas = list(ClassTeacherAssignment.objects.filter(
        staff=staff,
        is_active=True,
        start_date__lte=date
    ).filter(
        models.Q(end_date__isnull=True) | models.Q(end_date__gte=date)
    ).select_related('section__grade_level', 'section__shift', 'section__academic_year'))

    class_sections = []
    ct_section_ids = set()

    for cta in ctas:
        sec = cta.section
        ct_section_ids.add(sec.id)
        view = section_day_view(sec, date, requesting_user=getattr(staff, 'user', None))
        class_sections.append({
            'section': sec,
            'shift': sec.shift,
            'grade': sec.grade_level,
            'student_count': view['counts']['roster_count'],
            'state': view['state'],
            'session': view['session'],
            'counts': view['counts'],
        })

    # Active subject teacher assignments (excluding sections where already class teacher)
    stas = list(SubjectTeacherAssignment.objects.filter(
        staff=staff,
        is_active=True,
        start_date__lte=date
    ).filter(
        models.Q(end_date__isnull=True) | models.Q(end_date__gte=date)
    ).exclude(
        section_id__in=ct_section_ids
    ).select_related('section__grade_level', 'section__shift', 'section__academic_year', 'subject'))

    subject_sections = []
    seen_sec_ids = set()
    for sta in stas:
        sec = sta.section
        if sec.id not in seen_sec_ids:
            seen_sec_ids.add(sec.id)
            view = section_day_view(sec, date, requesting_user=getattr(staff, 'user', None))
            subject_sections.append({
                'section': sec,
                'shift': sec.shift,
                'grade': sec.grade_level,
                'subject': sta.subject,
                'student_count': view['counts']['roster_count'],
                'state': view['state'],
                'session': view['session'],
                'counts': view['counts'],
            })

    return {
        'date': date,
        'is_teaching_day': is_teaching,
        'class_sections': class_sections,
        'subject_sections': subject_sections,
    }


def section_range_summary(section: Section, start: datetime.date, end: datetime.date) -> Dict[str, Any]:
    """Retrieve summary of student attendance across a date range per Section 2.2 and 5.5.

    Rate = (PRESENT + LATE) / (PRESENT + LATE + ABSENT + EXCUSED) over SUBMITTED/LOCKED sessions only.
    No sessions = None (not 0 and not 100).
    """
    exp_dates = expected_dates(section, start=start, end=end)

    submitted_sessions = list(AttendanceSession.objects.filter(
        section=section,
        status__in=[SessionStatus.SUBMITTED, SessionStatus.LOCKED],
        date__gte=start,
        date__lte=end
    ).order_by('date'))

    submitted_dates = {s.date for s in submitted_sessions}
    not_submitted_dates = sorted([d for d in exp_dates if d not in submitted_dates])

    # Enrolled students covering any part of [start, end]
    enrollments = list(Enrollment.objects.filter(
        section=section,
        start_date__lte=end
    ).filter(
        models.Q(end_date__isnull=True) | models.Q(end_date__gte=start)
    ).exclude(
        status='CANCELLED'
    ).filter(
        student__is_archived=False
    ).exclude(
        student__status='APPLICANT'
    ).select_related('student').order_by('student__last_name', 'student__first_name'))

    students = [e.student for e in enrollments]
    student_ids = [s.id for s in students]
    enrollment_by_student = {e.student_id: e for e in enrollments}

    # Aggregate counts per student across submitted/locked sessions in one query
    raw_counts = AttendanceRecord.objects.filter(
        session__in=submitted_sessions,
        student_id__in=student_ids
    ).values('student_id', 'status').annotate(total=models.Count('id'))

    counts_by_student: Dict[str, Dict[str, int]] = {
        str(sid): {'PRESENT': 0, 'LATE': 0, 'ABSENT': 0, 'EXCUSED': 0}
        for sid in student_ids
    }
    for row in raw_counts:
        sid = str(row['student_id'])
        if sid in counts_by_student:
            counts_by_student[sid][row['status']] = row['total']

    student_rows = []
    for s in students:
        sc = counts_by_student.get(str(s.id), {'PRESENT': 0, 'LATE': 0, 'ABSENT': 0, 'EXCUSED': 0})
        p = sc['PRESENT']
        l = sc['LATE']
        a = sc['ABSENT']
        e = sc['EXCUSED']
        tot = p + l + a + e
        rate = round(((p + l) / tot) * 100, 1) if tot > 0 else None

        enr = enrollment_by_student.get(s.id)
        # Expected dates for this student: from enrollment start date, up to enrollment end date (if any)
        s_exp_dates = [
            d for d in exp_dates
            if (enr is None or (d >= enr.start_date and (enr.end_date is None or d <= enr.end_date)))
        ]
        s_submitted_dates = [
            d for d in submitted_dates
            if (enr is None or (d >= enr.start_date and (enr.end_date is None or d <= enr.end_date)))
        ]
        s_missing_count = max(0, len(s_exp_dates) - len(s_submitted_dates))

        student_rows.append({
            'student': s,
            'enrollment': enr,
            'present_count': p,
            'late_count': l,
            'absent_count': a,
            'excused_count': e,
            'total_sessions': tot,
            'expected_days_count': len(s_exp_dates),
            'submitted_days_count': len(s_submitted_dates),
            'missing_days_count': s_missing_count,
            'rate': rate,
        })

    return {
        'section': section,
        'start_date': start,
        'end_date': end,
        'expected_days_count': len(exp_dates),
        'submitted_days_count': len(submitted_sessions),
        'missing_days_count': len(not_submitted_dates),
        'expected_dates': exp_dates,
        'submitted_dates': sorted(list(submitted_dates)),
        'not_submitted_dates': not_submitted_dates,
        'students': student_rows,
    }


def student_attendance_summary(
    student: Student,
    start: Optional[datetime.date] = None,
    end: Optional[datetime.date] = None
) -> Dict[str, Any]:
    """Stable selector returning attendance summary counts and rate for a student per Section 5.9.

    Reused across modules (e.g. parent portal in Phase 5).
    """
    records_qs = AttendanceRecord.objects.filter(
        student=student,
        session__status__in=[SessionStatus.SUBMITTED, SessionStatus.LOCKED]
    )
    if start:
        records_qs = records_qs.filter(session__date__gte=start)
    if end:
        records_qs = records_qs.filter(session__date__lte=end)

    counts_raw = records_qs.values('status').annotate(total=models.Count('id'))
    status_map = {row['status']: row['total'] for row in counts_raw}

    p = status_map.get(AttendanceStatus.PRESENT, 0)
    l = status_map.get(AttendanceStatus.LATE, 0)
    a = status_map.get(AttendanceStatus.ABSENT, 0)
    e = status_map.get(AttendanceStatus.EXCUSED, 0)
    tot = p + l + a + e
    rate = round(((p + l) / tot) * 100, 1) if tot > 0 else None

    return {
        'student_id': student.id,
        'start_date': start,
        'end_date': end,
        'present_count': p,
        'late_count': l,
        'absent_count': a,
        'excused_count': e,
        'total_sessions': tot,
        'rate': rate,
    }


def student_attendance(
    student: Student,
    start: Optional[datetime.date] = None,
    end: Optional[datetime.date] = None,
    requesting_user=None
) -> Dict[str, Any]:
    """Retrieve full student attendance view (summary + day list) per Section 5.6.

    Notes are visible only where permitted by Section 2.11.
    """
    summary = student_attendance_summary(student, start=start, end=end)

    records_qs = AttendanceRecord.objects.filter(
        student=student,
        session__status__in=[SessionStatus.SUBMITTED, SessionStatus.LOCKED]
    ).select_related('session__section').order_by('-session__date')

    if start:
        records_qs = records_qs.filter(session__date__gte=start)
    if end:
        records_qs = records_qs.filter(session__date__lte=end)

    day_list = []
    for rec in records_qs:
        can_notes = user_can_view_attendance_notes(requesting_user, rec.session.section, rec.session.date)
        day_list.append({
            'date': rec.session.date,
            'section': rec.session.section,
            'status': rec.status,
            'note': rec.note if can_notes else '',
        })

    return {
        'student': student,
        'summary': summary,
        'days': day_list,
    }


def concerns(
    start: Optional[datetime.date] = None,
    end: Optional[datetime.date] = None,
    filters: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Retrieve students with attendance concerns per Section 5.7:

    - Students with ABSENT/EXCUSED for >= ATTENDANCE_CONSECUTIVE_ABSENCE_ALERT consecutive submitted teaching days
    - Students with rate < ATTENDANCE_LOW_RATE_PERCENT
    Filterable by grade, section, and shift.
    """
    filters = filters or {}
    grade_id = filters.get('grade') or filters.get('grade_id')
    section_id = filters.get('section') or filters.get('section_id')
    shift_id = filters.get('shift') or filters.get('shift_id')

    consecutive_threshold = getattr(settings, 'ATTENDANCE_CONSECUTIVE_ABSENCE_ALERT', 3)
    low_rate_threshold = getattr(settings, 'ATTENDANCE_LOW_RATE_PERCENT', 85)

    enrollments_qs = Enrollment.objects.filter(
        status='ENROLLED',
        student__is_archived=False
    ).exclude(
        student__status='APPLICANT'
    ).select_related('student', 'section__grade_level', 'section__shift')

    if grade_id:
        enrollments_qs = enrollments_qs.filter(section__grade_level_id=grade_id)
    if section_id:
        enrollments_qs = enrollments_qs.filter(section_id=section_id)
    if shift_id:
        enrollments_qs = enrollments_qs.filter(section__shift_id=shift_id)

    enrollments = list(enrollments_qs)
    student_enrollment_map = {e.student_id: e for e in enrollments}
    scoped_student_ids = list(student_enrollment_map.keys())

    records_qs = AttendanceRecord.objects.filter(
        session__status__in=[SessionStatus.SUBMITTED, SessionStatus.LOCKED],
        student_id__in=scoped_student_ids
    ).select_related('session').order_by('student_id', 'session__date')

    if start:
        records_qs = records_qs.filter(session__date__gte=start)
    if end:
        records_qs = records_qs.filter(session__date__lte=end)

    records_by_student = defaultdict(list)
    for r in records_qs:
        records_by_student[r.student_id].append(r)

    consecutive_absence_students = []
    low_rate_students = []

    for sid, recs in records_by_student.items():
        enrollment = student_enrollment_map[sid]
        student = enrollment.student
        sec = enrollment.section

        p = sum(1 for r in recs if r.status == AttendanceStatus.PRESENT)
        l = sum(1 for r in recs if r.status == AttendanceStatus.LATE)
        a = sum(1 for r in recs if r.status == AttendanceStatus.ABSENT)
        e = sum(1 for r in recs if r.status == AttendanceStatus.EXCUSED)
        tot = p + l + a + e
        rate = round(((p + l) / tot) * 100, 1) if tot > 0 else None

        # Calculate max consecutive streak of ABSENT/EXCUSED across submitted teaching days
        max_streak = 0
        cur_streak = 0
        for r in recs:
            if r.status in (AttendanceStatus.ABSENT, AttendanceStatus.EXCUSED):
                cur_streak += 1
                if cur_streak > max_streak:
                    max_streak = cur_streak
            else:
                cur_streak = 0

        item = {
            'student': student,
            'section': sec,
            'present_count': p,
            'late_count': l,
            'absent_count': a,
            'excused_count': e,
            'total_sessions': tot,
            'rate': rate,
            'consecutive_absences': max_streak,
        }

        if max_streak >= consecutive_threshold:
            consecutive_absence_students.append(item)

        if rate is not None and rate < low_rate_threshold:
            low_rate_students.append(item)

    consecutive_absence_students.sort(key=lambda x: -x['consecutive_absences'])
    low_rate_students.sort(key=lambda x: x['rate'] if x['rate'] is not None else 0)

    return {
        'consecutive_absence_students': consecutive_absence_students,
        'low_rate_students': low_rate_students,
        'threshold_consecutive': consecutive_threshold,
        'threshold_low_rate': low_rate_threshold,
    }
