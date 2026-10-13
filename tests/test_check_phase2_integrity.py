import datetime
import json
import pytest
from io import StringIO
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject
from apps.attendance.models import (
    AttendanceSession,
    AttendanceRecord,
    AttendanceStatus,
    SessionStatus,
    SchoolClosure,
    StaffSessionStatus,
    StaffAttendanceSession,
    StaffAttendanceRecord,
    StaffAttendanceStatus,
)
from apps.staff.models import (
    StaffMember,
    Position,
    StaffCategory,
    StaffStatus,
    ClassTeacherAssignment,
    SubjectTeacherAssignment,
)
from apps.students.models import Student, Enrollment, EnrollmentStatus
from apps.timetable.models import (
    TimetableEntry,
    TeachingDay,
    Period,
    PeriodKind,
)
from apps.core.management.commands.check_phase2_integrity import (
    check_a_student_session_counts,
    check_b_staff_session_counts,
    check_c_submitted_sessions_invalid,
    check_d_timetable_entry_staff_mismatch,
    check_e_timetable_entry_structure_invalid,
    check_f_teacher_assignments_invalid,
    check_g_left_staff_active_assignments_or_login,
    check_h_student_sessions_unsupported_enrollment,
    check_i_closures_overlapping_submitted_sessions,
    check_j_active_users_for_left_staff,
)


@pytest.fixture
def integrity_base(db):
    admin_user = User.objects.create_user(
        phone_number='+252615000111',
        password='Password123!',
        first_name='Admin',
        last_name='User'
    )
    shift = Shift.objects.create(name='Morning', code='MORN_INT', start_time='07:30', end_time='12:30')
    ay = AcademicYear.objects.create(
        name='2025/2026',
        start_date=datetime.date(2025, 9, 1),
        end_date=datetime.date(2026, 6, 30),
        is_current=True
    )
    gl = GradeLevel.objects.create(name='Grade 1', short_code='G1_INT', order=1)
    section = Section.objects.create(name='1A', grade_level=gl, academic_year=ay, shift=shift)
    subject = Subject.objects.create(name='Math', code='MATH_INT')

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title='Teacher', category=cat_teach)
    teacher = StaffMember.objects.create(
        staff_number='STF-INT-01',
        first_name='Ahmed',
        last_name='Ali',
        phone_number='+252615000112',
        hire_date=datetime.date(2025, 1, 1),
        position=pos,
        status=StaffStatus.ACTIVE
    )
    teacher.shifts.add(shift)

    for day in range(7):
        TeachingDay.objects.update_or_create(
            weekday=day,
            defaults={'is_teaching': (day in [0, 1, 2, 3, 4])}
        )

    period = Period.objects.create(
        shift=shift,
        name='Period 1',
        kind=PeriodKind.LESSON,
        order=1,
        start_time=datetime.time(8, 0),
        end_time=datetime.time(8, 45),
        is_active=True
    )

    return {
        'admin_user': admin_user,
        'shift': shift,
        'ay': ay,
        'gl': gl,
        'section': section,
        'subject': subject,
        'teacher': teacher,
        'period': period,
    }


def test_clean_database_reports_zero_problems_and_exits_0(integrity_base):
    out = StringIO()
    with pytest.raises(SystemExit) as exc_info:
        call_command('check_phase2_integrity', stdout=out)
    assert exc_info.value.code == 0
    assert "All integrity checks passed successfully (0 problems)." in out.getvalue()


def test_clean_database_json_output(integrity_base):
    out = StringIO()
    with pytest.raises(SystemExit) as exc_info:
        call_command('check_phase2_integrity', '--json', stdout=out)
    assert exc_info.value.code == 0
    data = json.loads(out.getvalue())
    assert data['total_problems'] == 0
    assert len(data['checks']) == 10


def test_check_a_corrupted_student_session_counts(integrity_base):
    section = integrity_base['section']
    user = integrity_base['admin_user']
    session = AttendanceSession.objects.create(
        section=section,
        date=datetime.date(2026, 3, 2),
        opened_by=user,
        status=SessionStatus.DRAFT,
        roster_count=10,  # Corrupted: 10 vs 0 real records
        present_count=5
    )
    offending = check_a_student_session_counts()
    assert str(session.id) in offending


def test_check_b_corrupted_staff_session_counts(integrity_base):
    shift = integrity_base['shift']
    user = integrity_base['admin_user']
    session = StaffAttendanceSession.objects.create(
        date=datetime.date(2026, 3, 2),
        shift=shift,
        opened_by=user,
        status=StaffSessionStatus.OPEN,
        roster_count=5,  # Corrupted
        present_count=2
    )
    offending = check_b_staff_session_counts()
    assert str(session.id) in offending


def test_check_c_submitted_with_zero_records_or_unmarked(integrity_base):
    section = integrity_base['section']
    shift = integrity_base['shift']
    user = integrity_base['admin_user']
    teacher = integrity_base['teacher']

    # 1. Student session SUBMITTED with 0 records
    student_sess = AttendanceSession.objects.create(
        section=section,
        date=datetime.date(2026, 3, 2),
        opened_by=user,
        status=SessionStatus.SUBMITTED,
        roster_count=0
    )

    # 2. Staff session SUBMITTED with UNMARKED record
    staff_sess = StaffAttendanceSession.objects.create(
        date=datetime.date(2026, 3, 2),
        shift=shift,
        opened_by=user,
        status=SessionStatus.SUBMITTED,
        roster_count=1,
        unmarked_count=1
    )
    StaffAttendanceRecord.objects.create(
        session=staff_sess,
        staff=teacher,
        status=StaffAttendanceStatus.UNMARKED
    )

    offending = check_c_submitted_sessions_invalid()
    assert f"student_session:{student_sess.id}" in offending
    assert f"staff_session:{staff_sess.id}" in offending


def test_check_d_timetable_entry_staff_mismatch(integrity_base):
    section = integrity_base['section']
    subject = integrity_base['subject']
    period = integrity_base['period']
    user = integrity_base['admin_user']
    ay = integrity_base['ay']

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title='Teacher 2', category=cat_teach)
    teacher_b = StaffMember.objects.create(
        staff_number='STF-INT-02',
        first_name='Ali',
        last_name='Hassan',
        phone_number='+252615000113',
        hire_date=datetime.date(2025, 1, 1),
        position=pos,
        status=StaffStatus.ACTIVE
    )

    # Entry placed with teacher_b
    entry = TimetableEntry.objects.create(
        section=section,
        subject=subject,
        period=period,
        weekday=0,
        staff=teacher_b,
        is_active=True,
        created_by=user,
        academic_year=ay,
        start_time=period.start_time,
        end_time=period.end_time
    )

    # But active SubjectTeacherAssignment is with teacher A
    SubjectTeacherAssignment.objects.create(
        section=section,
        subject=subject,
        staff=integrity_base['teacher'],
        is_active=True,
        created_by=user
    )

    offending = check_d_timetable_entry_staff_mismatch()
    assert str(entry.id) in offending


def test_check_e_timetable_entry_structure_invalid(integrity_base):
    section = integrity_base['section']
    subject = integrity_base['subject']
    period = integrity_base['period']
    user = integrity_base['admin_user']
    ay = integrity_base['ay']
    teacher = integrity_base['teacher']

    # Entry with non-teaching weekday (e.g. Sunday = 6)
    TeachingDay.objects.filter(weekday=6).update(is_teaching=False)
    entry = TimetableEntry.objects.create(
        section=section,
        subject=subject,
        period=period,
        weekday=6,
        staff=teacher,
        is_active=True,
        created_by=user,
        academic_year=ay,
        start_time=period.start_time,
        end_time=period.end_time
    )

    offending = check_e_timetable_entry_structure_invalid()
    assert str(entry.id) in offending


def test_check_f_teacher_assignments_invalid(integrity_base):
    section = integrity_base['section']
    user = integrity_base['admin_user']

    # Inactive / suspended staff assigned
    cat_admin, _ = StaffCategory.objects.get_or_create(code='ADMINISTRATIVE', defaults={'name': 'Administrative'})
    pos = Position.objects.create(title='Non Teaching', category=cat_admin)
    staff_non_teaching = StaffMember.objects.create(
        staff_number='STF-INT-03',
        first_name='Admin',
        last_name='Clerk',
        phone_number='+252615000114',
        hire_date=datetime.date(2025, 1, 1),
        position=pos,
        status=StaffStatus.ACTIVE
    )

    ca = ClassTeacherAssignment.objects.create(
        section=section,
        staff=staff_non_teaching,
        is_active=True,
        created_by=user
    )

    offending = check_f_teacher_assignments_invalid()
    assert f"class_assignment:{ca.id}" in offending


def test_check_g_left_staff_active_assignments_or_login(integrity_base):
    section = integrity_base['section']
    user = integrity_base['admin_user']
    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title='Teacher Left', category=cat_teach)

    staff_left = StaffMember.objects.create(
        staff_number='STF-INT-04',
        first_name='Left',
        last_name='Teacher',
        phone_number='+252615000115',
        hire_date=datetime.date(2025, 1, 1),
        position=pos,
        status=StaffStatus.RESIGNED
    )

    ClassTeacherAssignment.objects.create(
        section=section,
        staff=staff_left,
        is_active=True,
        created_by=user
    )

    offending = check_g_left_staff_active_assignments_or_login()
    assert str(staff_left.id) in offending


def test_check_h_submitted_student_session_unsupported_enrollment(integrity_base):
    section = integrity_base['section']
    user = integrity_base['admin_user']

    student = Student.objects.create(
        first_name='Sam',
        last_name='Student',
        gender='MALE',
        date_of_birth=datetime.date(2018, 1, 1)
    )

    session = AttendanceSession.objects.create(
        section=section,
        date=datetime.date(2026, 3, 2),
        opened_by=user,
        status=SessionStatus.SUBMITTED,
        roster_count=1,
        present_count=1
    )
    rec = AttendanceRecord.objects.create(
        session=session,
        student=student,
        status=AttendanceStatus.PRESENT,
        marked_by=user
    )

    # Student has NO enrollment in this section
    offending = check_h_student_sessions_unsupported_enrollment()
    assert f"session:{session.id}/record:{rec.id}" in offending


def test_check_i_closures_overlapping_submitted_sessions(integrity_base):
    shift = integrity_base['shift']
    user = integrity_base['admin_user']

    closure = SchoolClosure.objects.create(
        start_date=datetime.date(2026, 3, 1),
        end_date=datetime.date(2026, 3, 5),
        reason='Emergency Storm',
        shift=shift,
        created_by=user,
        is_active=True
    )

    # Submitted staff session in range
    StaffAttendanceSession.objects.create(
        date=datetime.date(2026, 3, 2),
        shift=shift,
        opened_by=user,
        status=SessionStatus.SUBMITTED,
        roster_count=1
    )

    offending = check_i_closures_overlapping_submitted_sessions()
    assert str(closure.id) in offending


def test_check_j_active_users_for_left_staff(integrity_base):
    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title='Teacher J', category=cat_teach)
    linked_user = User.objects.create_user(
        phone_number='+252615000116',
        password='Password123!',
        first_name='Left',
        last_name='User',
        is_active=True
    )

    staff_left = StaffMember.objects.create(
        user=linked_user,
        staff_number='STF-INT-05',
        first_name='Left',
        last_name='Staff',
        phone_number='+252615000116',
        hire_date=datetime.date(2025, 1, 1),
        position=pos,
        status=StaffStatus.RESIGNED
    )

    offending = check_j_active_users_for_left_staff()
    assert str(linked_user.id) in offending


def test_command_fails_with_exit_code_1_when_problems_exist(integrity_base):
    section = integrity_base['section']
    user = integrity_base['admin_user']
    AttendanceSession.objects.create(
        section=section,
        date=datetime.date(2026, 3, 2),
        opened_by=user,
        status=SessionStatus.DRAFT,
        roster_count=999
    )

    out = StringIO()
    with pytest.raises(SystemExit) as exc_info:
        call_command('check_phase2_integrity', stdout=out)
    assert exc_info.value.code == 1
    assert "Integrity check failed:" in out.getvalue()
