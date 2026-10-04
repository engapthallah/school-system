import datetime
from typing import List, Optional, Set, Dict, Any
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
from apps.staff.models import ClassTeacherAssignment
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
