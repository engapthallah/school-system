import datetime
import pytest
from django.core.exceptions import ValidationError

from apps.accounts.models import Role, User
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift
from apps.attendance.models import (
    AttendanceSession,
    AttendanceRecord,
    AttendanceStatus,
    SessionStatus,
    SchoolClosure,
)
from apps.attendance.selectors import (
    expected_dates,
    section_range_summary,
    student_attendance_summary,
    student_attendance,
    section_day_view,
    school_day_dashboard,
    concerns,
)
from apps.attendance.services import open_session, mark_student, submit_session
from apps.students.models import Student, Enrollment, StudentStatus
from apps.timetable.models import TeachingDay


@pytest.fixture
def reports_setup(db):
    ay = AcademicYear.objects.create(
        name='2026-2027',
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2027, 6, 30)
    )
    grade = GradeLevel.objects.create(name='Grade 1', short_code='G1', order=1)
    shift_morning = Shift.objects.create(name='Morning', code='MORN_REP', start_time='07:30', end_time='12:30')
    shift_afternoon = Shift.objects.create(name='Afternoon', code='AFT_REP', start_time='13:00', end_time='17:30')

    sec_morning = Section.objects.create(
        name='1A Morning',
        grade_level=grade,
        academic_year=ay,
        shift=shift_morning
    )
    sec_afternoon = Section.objects.create(
        name='1A Afternoon',
        grade_level=grade,
        academic_year=ay,
        shift=shift_afternoon
    )

    # Ensure teaching days exist: Monday(0) to Friday(4)
    for w in range(5):
        TeachingDay.objects.update_or_create(
            weekday=w,
            defaults={'is_teaching': True}
        )
    for w in (5, 6):
        TeachingDay.objects.update_or_create(
            weekday=w,
            defaults={'is_teaching': False}
        )

    teacher_role, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})
    ct_user = User.objects.create_user(phone_number='+252615999001', password='Password123!', first_name='CT', last_name='Rep')
    ct_user.roles.add(teacher_role)

    return {
        'ay': ay,
        'grade': grade,
        'shift_morning': shift_morning,
        'shift_afternoon': shift_afternoon,
        'sec_morning': sec_morning,
        'sec_afternoon': sec_afternoon,
        'ct_user': ct_user,
    }


def test_expected_dates_closure_shift_aware(reports_setup, monkeypatch):
    """TeachingDay minus SchoolClosure is shift-aware."""
    sec_m = reports_setup['sec_morning']
    sec_a = reports_setup['sec_afternoon']
    ay = reports_setup['ay']

    # Enroll a student in each section
    s1 = Student.objects.create(first_name='A', last_name='One', admission_number='ADM-R1', date_of_birth=datetime.date(2018, 1, 1), gender='MALE', status=StudentStatus.ACTIVE)
    s2 = Student.objects.create(first_name='B', last_name='Two', admission_number='ADM-R2', date_of_birth=datetime.date(2018, 1, 1), gender='MALE', status=StudentStatus.ACTIVE)
    Enrollment.objects.create(student=s1, section=sec_m, academic_year=ay, start_date=datetime.date(2026, 9, 1))
    Enrollment.objects.create(student=s2, section=sec_a, academic_year=ay, start_date=datetime.date(2026, 9, 1))

    # Freeze today to 2026-10-16 (Friday)
    today = datetime.date(2026, 10, 16)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)

    # Date range: Monday 2026-10-12 to Friday 2026-10-16
    d_mon = datetime.date(2026, 10, 12)
    d_tue = datetime.date(2026, 10, 13)
    d_wed = datetime.date(2026, 10, 14)
    d_thu = datetime.date(2026, 10, 15)
    d_fri = datetime.date(2026, 10, 16)

    # 1. School closure on Tuesday for MORNING shift only
    SchoolClosure.objects.create(
        start_date=d_tue,
        end_date=d_tue,
        reason='Morning Water Maintenance',
        shift=reports_setup['shift_morning'],
        created_by=reports_setup['ct_user'],
        is_active=True
    )

    # 2. School closure on Thursday for ALL shifts (shift is None)
    SchoolClosure.objects.create(
        start_date=d_thu,
        end_date=d_thu,
        reason='National Public Holiday',
        shift=None,
        created_by=reports_setup['ct_user'],
        is_active=True
    )

    exp_m = expected_dates(sec_m, start=d_mon, end=d_fri)
    exp_a = expected_dates(sec_a, start=d_mon, end=d_fri)

    # Morning section excludes Tuesday (morning closure) and Thursday (all shifts)
    assert d_tue not in exp_m
    assert d_thu not in exp_m
    assert exp_m == [d_mon, d_wed, d_fri]

    # Afternoon section includes Tuesday, but excludes Thursday (all shifts)
    assert d_tue in exp_a
    assert d_thu not in exp_a
    assert exp_a == [d_mon, d_tue, d_wed, d_fri]


def test_expected_dates_future_dates_and_year_bounds(reports_setup, monkeypatch):
    """expected_dates strictly excludes future dates and dates outside academic year."""
    sec = reports_setup['sec_morning']
    ay = reports_setup['ay']

    s = Student.objects.create(first_name='C', last_name='Three', admission_number='ADM-R3', date_of_birth=datetime.date(2018, 1, 1), gender='MALE', status=StudentStatus.ACTIVE)
    Enrollment.objects.create(student=s, section=sec, academic_year=ay, start_date=datetime.date(2026, 9, 1))

    # Freeze today to Wednesday 2026-10-14
    today = datetime.date(2026, 10, 14)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)

    # Query range requesting future dates: from today to next month
    exp = expected_dates(sec, start=datetime.date(2026, 10, 12), end=datetime.date(2026, 11, 30))

    # All returned dates must be <= today
    assert all(d <= today for d in exp)
    assert max(exp) == today

    # Query range strictly in future returns empty
    exp_future = expected_dates(sec, start=datetime.date(2026, 10, 15), end=datetime.date(2026, 10, 20))
    assert exp_future == []

    # Query range starting before academic year start caps at academic year start
    exp_early = expected_dates(sec, start=datetime.date(2026, 8, 1), end=datetime.date(2026, 9, 10))
    assert all(d >= ay.start_date for d in exp_early)


def test_mid_year_joiners_and_roster_window(reports_setup, monkeypatch):
    """section_range_summary computes student expected dates and missing registers from enrollment start."""
    sec = reports_setup['sec_morning']
    ay = reports_setup['ay']
    ct_user = reports_setup['ct_user']

    # Student 1 enrolled from year start
    s_full = Student.objects.create(first_name='Full', last_name='Year', admission_number='ADM-R4', date_of_birth=datetime.date(2018, 1, 1), gender='MALE', status=StudentStatus.ACTIVE)
    Enrollment.objects.create(student=s_full, section=sec, academic_year=ay, start_date=datetime.date(2026, 9, 1))

    # Student 2 enrolled mid-year on 2026-10-05 (Monday)
    s_joiner = Student.objects.create(first_name='Mid', last_name='Joiner', admission_number='ADM-R5', date_of_birth=datetime.date(2018, 1, 1), gender='FEMALE', status=StudentStatus.ACTIVE)
    Enrollment.objects.create(student=s_joiner, section=sec, academic_year=ay, start_date=datetime.date(2026, 10, 5))

    # Student 3 enrolled from year start, but withdrew with effective_date 2026-10-09 (end_date 2026-10-08)
    s_withdrawn = Student.objects.create(first_name='With', last_name='Drawn', admission_number='ADM-R6', date_of_birth=datetime.date(2018, 1, 1), gender='MALE', status=StudentStatus.WITHDRAWN)
    Enrollment.objects.create(student=s_withdrawn, section=sec, academic_year=ay, start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2026, 10, 8), status='WITHDRAWN')

    # Freeze today to 2026-10-16 (Friday)
    today = datetime.date(2026, 10, 16)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)

    # Create submitted sessions for:
    # 2026-09-15 (Tuesday) - before joiner enrolled
    # 2026-10-06 (Tuesday) - joiner is enrolled; withdrawn is enrolled
    # 2026-10-13 (Tuesday) - joiner is enrolled; withdrawn is no longer enrolled
    dates = [
        datetime.date(2026, 9, 15),
        datetime.date(2026, 10, 6),
        datetime.date(2026, 10, 13),
    ]

    for d in dates:
        sess = AttendanceSession.objects.create(
            section=sec,
            date=d,
            shift=sec.shift,
            academic_year=ay,
            status=SessionStatus.SUBMITTED,
            opened_by=ct_user
        )
        # Mark s_full on all 3
        AttendanceRecord.objects.create(session=sess, student=s_full, status=AttendanceStatus.PRESENT, marked_by=ct_user)
        # Mark s_joiner only on dates >= 2026-10-05
        if d >= datetime.date(2026, 10, 5):
            AttendanceRecord.objects.create(session=sess, student=s_joiner, status=AttendanceStatus.PRESENT, marked_by=ct_user)
        # Mark s_withdrawn only on dates <= 2026-10-08
        if d <= datetime.date(2026, 10, 8):
            AttendanceRecord.objects.create(session=sess, student=s_withdrawn, status=AttendanceStatus.ABSENT, marked_by=ct_user)

    summary = section_range_summary(sec, start=datetime.date(2026, 9, 1), end=datetime.date(2026, 10, 16))

    row_map = {r['student'].id: r for r in summary['students']}

    # 1. Full-year student
    r_full = row_map[s_full.id]
    assert r_full['present_count'] == 3
    assert r_full['total_sessions'] == 3
    assert r_full['rate'] == 100.0
    assert r_full['submitted_days_count'] == 3

    # 2. Mid-year joiner: expected days count is strictly from 2026-10-05 onwards!
    r_joiner = row_map[s_joiner.id]
    assert r_joiner['present_count'] == 2
    assert r_joiner['absent_count'] == 0
    assert r_joiner['total_sessions'] == 2
    assert r_joiner['rate'] == 100.0
    assert r_joiner['submitted_days_count'] == 2
    # Verify September dates were not included in expected days for joiner
    assert r_joiner['expected_days_count'] < r_full['expected_days_count']

    # 3. Withdrawn student: expected days count stops at 2026-10-08!
    r_withdrawn = row_map[s_withdrawn.id]
    assert r_withdrawn['absent_count'] == 2
    assert r_withdrawn['total_sessions'] == 2
    assert r_withdrawn['rate'] == 0.0
    assert r_withdrawn['submitted_days_count'] == 2


def test_locked_sessions_included_in_all_selectors(reports_setup, monkeypatch):
    """LOCKED sessions are counted alongside SUBMITTED sessions in reports and selectors."""
    sec = reports_setup['sec_morning']
    ay = reports_setup['ay']
    ct_user = reports_setup['ct_user']

    s = Student.objects.create(first_name='L', last_name='Student', admission_number='ADM-R7', date_of_birth=datetime.date(2018, 1, 1), gender='MALE', status=StudentStatus.ACTIVE)
    Enrollment.objects.create(student=s, section=sec, academic_year=ay, start_date=datetime.date(2026, 9, 1))

    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)

    # Create LOCKED session
    locked_session = AttendanceSession.objects.create(
        section=sec,
        date=today,
        shift=sec.shift,
        academic_year=ay,
        status=SessionStatus.LOCKED,
        opened_by=ct_user,
        roster_count=1,
        present_count=1
    )
    rec = AttendanceRecord.objects.create(
        session=locked_session,
        student=s,
        status=AttendanceStatus.PRESENT,
        marked_by=ct_user
    )

    # 1. section_day_view
    s_view = section_day_view(sec, today)
    assert s_view['state'] == 'LOCKED'
    assert s_view['counts']['present_percentage'] == 100.0

    # 2. school_day_dashboard
    dash = school_day_dashboard(today)
    assert dash['summary']['submitted_sections_count'] == 1
    assert dash['summary']['school_present_percentage'] == 100.0

    # 3. section_range_summary
    s_summary = section_range_summary(sec, today, today)
    assert s_summary['submitted_days_count'] == 1
    assert s_summary['students'][0]['rate'] == 100.0

    # 4. student_attendance_summary
    stu_summary = student_attendance_summary(s, today, today)
    assert stu_summary['total_sessions'] == 1
    assert stu_summary['rate'] == 100.0

    # 5. student_attendance
    stu_att = student_attendance(s, today, today)
    assert len(stu_att['days']) == 1

    # 6. concerns
    concern_data = concerns(today, today)
    # 100% rate so student should not be in low_rate_students
    assert len(concern_data['low_rate_students']) == 0
