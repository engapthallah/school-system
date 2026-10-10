import time
import datetime
import pytest
from datetime import date, time as dtime
from django.urls import reverse
from django.test.utils import CaptureQueriesContext
from django.db import connection

from apps.accounts.models import Role, User
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject, GradeLevelSubject
from apps.staff.models import Position, StaffCategory, StaffMember, StaffStatus, ClassTeacherAssignment, SubjectTeacherAssignment
from apps.staff.services import assign_subject_teacher
from apps.staff.selectors import get_teacher_workload
from apps.students.models import Student, StudentStatus, Enrollment, EnrollmentStatus
from apps.students.selectors import students_visible_to
from apps.timetable.models import TeachingDay, Period, PeriodKind, TimetableEntry, SubjectWeeklyLoad
from apps.timetable.services import place_entry, set_subject_weekly_load
from apps.timetable.selectors import (
    get_section_grid, get_teacher_timetable, get_teacher_today_schedule,
    get_section_completeness, get_teacher_weekly_load
)


@pytest.fixture
def perf_setup(db, create_roles):
    """Fixture providing base setup for performance tests."""
    admin = User.objects.create_user(
        phone_number='+252615998001',
        password='Password123!',
        first_name='Admin',
        last_name='Perf',
        is_staff=True,
        is_superuser=True
    )
    admin.roles.add(create_roles[RoleCode.ADMIN])

    year = AcademicYear.objects.create(
        name="2026/2027",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 6, 30),
        is_active=True,
        is_current=True
    )

    shift_m = Shift.objects.create(name="Morning Shift", code="M_PERF", order=1, is_active=True)
    shift_a = Shift.objects.create(name="Afternoon Shift", code="A_PERF", order=2, is_active=True)

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    cat_supp, _ = StaffCategory.objects.get_or_create(code='SUPPORT', defaults={'name': 'Support'})
    pos_t = Position.objects.create(
        title="Perf Teacher",
        category=cat_teach,
        default_role_code=RoleCode.TEACHER,
        order=1
    )
    pos_s = Position.objects.create(
        title="Perf Guard",
        category=cat_supp,
        default_role_code=None,
        order=2
    )

    grade = GradeLevel.objects.create(name="Perf Grade 1", short_code="PG1", order=1, is_active=True)
    subj1 = Subject.objects.create(name="Perf Math", code="PMATH", is_active=True)
    subj2 = Subject.objects.create(name="Perf English", code="PENG", is_active=True)
    GradeLevelSubject.objects.create(grade_level=grade, subject=subj1)
    GradeLevelSubject.objects.create(grade_level=grade, subject=subj2)

    return {
        'admin': admin,
        'year': year,
        'shift_m': shift_m,
        'shift_a': shift_a,
        'pos_teacher': pos_t,
        'pos_support': pos_s,
        'grade': grade,
        'subj1': subj1,
        'subj2': subj2,
    }


@pytest.mark.django_db
def test_staff_directory_constant_query_count(client, perf_setup):
    """
    Staff directory view query count remains constant regardless of whether
    there are 5 staff members or 30 staff members.
    """
    admin = perf_setup['admin']
    client.force_login(admin)
    pos_t = perf_setup['pos_teacher']
    shift_m = perf_setup['shift_m']

    # 1. Create small dataset (5 staff members)
    for i in range(5):
        s = StaffMember.objects.create(
            staff_number=f"PERF-S-{i:03d}",
            first_name=f"First{i}",
            last_name=f"Last{i}",
            gender="M",
            phone_number=f"+252618001{i:03d}",
            position=pos_t,
            hire_date=date(2025, 1, 1),
            status=StaffStatus.ACTIVE
        )
        s.shifts.add(shift_m)

    url = reverse('staff:directory')
    client.get(url)  # Warm up session and template loading

    start_time = time.time()
    with CaptureQueriesContext(connection) as small_queries:
        response_small = client.get(url)
    duration_small = time.time() - start_time

    assert response_small.status_code == 200
    q_small_count = len(small_queries.captured_queries)

    # 2. Add 25 more staff members (total 30 staff members)
    for i in range(5, 30):
        s = StaffMember.objects.create(
            staff_number=f"PERF-S-{i:03d}",
            first_name=f"First{i}",
            last_name=f"Last{i}",
            gender="F",
            phone_number=f"+252618001{i:03d}",
            position=pos_t,
            hire_date=date(2025, 1, 1),
            status=StaffStatus.ACTIVE
        )
        s.shifts.add(shift_m)

    start_time = time.time()
    with CaptureQueriesContext(connection) as large_queries:
        response_large = client.get(url)
    duration_large = time.time() - start_time

    assert response_large.status_code == 200
    q_large_count = len(large_queries.captured_queries)

    # Query counts must be identical (no N+1 queries)
    assert q_small_count == q_large_count, (
        f"Directory query count changed from {q_small_count} to {q_large_count} when staff increased"
    )
    # Generous time limit (under 3 seconds)
    assert duration_large < 3.0


@pytest.mark.django_db
def test_teacher_workload_constant_query_count(perf_setup):
    """
    Teacher workload selector query count remains constant as the number of teachers
    and sections grows.
    """
    year = perf_setup['year']
    pos_t = perf_setup['pos_teacher']
    shift_m = perf_setup['shift_m']
    grade = perf_setup['grade']
    subj1 = perf_setup['subj1']
    admin = perf_setup['admin']

    # Create 2 teachers and 2 sections with assignments
    t1 = StaffMember.objects.create(
        staff_number="WL-T-001",
        first_name="WLT1",
        last_name="Teacher",
        gender="M",
        phone_number="+252618002001",
        position=pos_t,
        hire_date=date(2025, 1, 1),
        status=StaffStatus.ACTIVE
    )
    t1.shifts.add(shift_m)

    sec1 = Section.objects.create(academic_year=year, grade_level=grade, name="WL-A", shift=shift_m)
    ClassTeacherAssignment.objects.create(section=sec1, staff=t1, start_date=date.today(), is_active=True, created_by=admin)

    with CaptureQueriesContext(connection) as small_queries:
        wl_small = get_teacher_workload(year)
    q_small_count = len(small_queries.captured_queries)
    assert len(wl_small) == 1

    # Add 10 more teachers, 10 more sections, and assignments
    for i in range(2, 12):
        ti = StaffMember.objects.create(
            staff_number=f"WL-T-{i:03d}",
            first_name=f"WLT{i}",
            last_name="Teacher",
            gender="M",
            phone_number=f"+252618002{i:03d}",
            position=pos_t,
            hire_date=date(2025, 1, 1),
            status=StaffStatus.ACTIVE
        )
        ti.shifts.add(shift_m)
        seci = Section.objects.create(academic_year=year, grade_level=grade, name=f"WL-SEC-{i}", shift=shift_m)
        ClassTeacherAssignment.objects.create(section=seci, staff=ti, start_date=date.today(), is_active=True, created_by=admin)
        SubjectTeacherAssignment.objects.create(section=seci, subject=subj1, staff=ti, start_date=date.today(), is_active=True, created_by=admin)

    with CaptureQueriesContext(connection) as large_queries:
        wl_large = get_teacher_workload(year)
    q_large_count = len(large_queries.captured_queries)
    assert len(wl_large) == 11

    # Query counts must be constant (fixed prefetch / aggregated queries)
    assert q_small_count == q_large_count, (
        f"Workload selector query count changed from {q_small_count} to {q_large_count}"
    )


@pytest.mark.django_db
def test_assignments_view_constant_query_count(client, perf_setup):
    """
    Assignments matrix screen query count remains constant regardless of
    number of sections and teachers.
    """
    admin = perf_setup['admin']
    client.force_login(admin)
    year = perf_setup['year']
    pos_t = perf_setup['pos_teacher']
    shift_m = perf_setup['shift_m']
    grade = perf_setup['grade']
    subj1 = perf_setup['subj1']

    # 1. Small setup: 2 sections, 2 teachers
    for i in range(1, 3):
        t = StaffMember.objects.create(
            staff_number=f"ASGN-T-{i:03d}",
            first_name=f"AsgnT{i}",
            last_name="Teacher",
            gender="M",
            phone_number=f"+252618003{i:03d}",
            position=pos_t,
            hire_date=date(2025, 1, 1),
            status=StaffStatus.ACTIVE
        )
        t.shifts.add(shift_m)
        sec = Section.objects.create(academic_year=year, grade_level=grade, name=f"ASGN-S-{i}", shift=shift_m)
        ClassTeacherAssignment.objects.create(section=sec, staff=t, start_date=date.today(), is_active=True, created_by=admin)
        SubjectTeacherAssignment.objects.create(section=sec, subject=subj1, staff=t, start_date=date.today(), is_active=True, created_by=admin)

    url = f"{reverse('staff:assignments')}?academic_year={year.id}"
    client.get(url)  # Warm up session and template rendering

    start_time = time.time()
    with CaptureQueriesContext(connection) as small_queries:
        res_small = client.get(url)
    dur_small = time.time() - start_time
    assert res_small.status_code == 200
    q_small_count = len(small_queries.captured_queries)

    # 2. Large setup: add 8 more sections and 8 more teachers
    for i in range(3, 11):
        t = StaffMember.objects.create(
            staff_number=f"ASGN-T-{i:03d}",
            first_name=f"AsgnT{i}",
            last_name="Teacher",
            gender="F",
            phone_number=f"+252618003{i:03d}",
            position=pos_t,
            hire_date=date(2025, 1, 1),
            status=StaffStatus.ACTIVE
        )
        t.shifts.add(shift_m)
        sec = Section.objects.create(academic_year=year, grade_level=grade, name=f"ASGN-S-{i}", shift=shift_m)
        ClassTeacherAssignment.objects.create(section=sec, staff=t, start_date=date.today(), is_active=True, created_by=admin)
        SubjectTeacherAssignment.objects.create(section=sec, subject=subj1, staff=t, start_date=date.today(), is_active=True, created_by=admin)

    start_time = time.time()
    with CaptureQueriesContext(connection) as large_queries:
        res_large = client.get(url)
    dur_large = time.time() - start_time
    assert res_large.status_code == 200
    q_large_count = len(large_queries.captured_queries)

    assert q_small_count == q_large_count, (
        f"Assignments view query count changed from {q_small_count} to {q_large_count}"
    )
    assert dur_large < 3.0


@pytest.mark.django_db
def test_teacher_student_scoping_constant_query_count(perf_setup):
    """
    students_visible_to for a TEACHER role runs with a constant number of queries
    independent of whether there are 5 students or 50 students enrolled.
    """
    year = perf_setup['year']
    pos_t = perf_setup['pos_teacher']
    shift_m = perf_setup['shift_m']
    grade = perf_setup['grade']
    admin = perf_setup['admin']

    teacher_user = User.objects.create_user(
        phone_number='+252618004001',
        password='Password123!',
        first_name='Scoping',
        last_name='Teacher'
    )
    role_teacher = Role.objects.get(code=RoleCode.TEACHER)
    teacher_user.roles.add(role_teacher)

    teacher_staff = StaffMember.objects.create(
        staff_number="SCOPE-T-001",
        first_name="Scoping",
        last_name="Teacher",
        gender="M",
        phone_number="+252618004001",
        position=pos_t,
        hire_date=date(2025, 1, 1),
        status=StaffStatus.ACTIVE,
        user=teacher_user
    )
    teacher_staff.shifts.add(shift_m)

    sec = Section.objects.create(academic_year=year, grade_level=grade, name="SCOPE-A", shift=shift_m)
    ClassTeacherAssignment.objects.create(section=sec, staff=teacher_staff, start_date=date.today(), is_active=True, created_by=admin)

    # 1. Enroll 3 students
    for i in range(1, 4):
        st = Student.objects.create(
            first_name=f"Student{i}",
            last_name="Perf",
            admission_number=f"SCOPE-ADM-{i:03d}",
            date_of_birth=date(2015, 1, 1),
            gender="M",
            status=StudentStatus.ACTIVE
        )
        Enrollment.objects.create(
            student=st,
            academic_year=year,
            section=sec,
            status=EnrollmentStatus.ENROLLED,
            start_date=year.start_date
        )

    # Warm up any lazy permission/role caching on user
    list(students_visible_to(teacher_user))

    with CaptureQueriesContext(connection) as small_queries:
        students_small = list(students_visible_to(teacher_user))
    q_small_count = len(small_queries.captured_queries)
    assert len(students_small) == 3

    # 2. Enroll 25 more students
    for i in range(4, 29):
        st = Student.objects.create(
            first_name=f"Student{i}",
            last_name="Perf",
            admission_number=f"SCOPE-ADM-{i:03d}",
            date_of_birth=date(2015, 1, 1),
            gender="F",
            status=StudentStatus.ACTIVE
        )
        Enrollment.objects.create(
            student=st,
            academic_year=year,
            section=sec,
            status=EnrollmentStatus.ENROLLED,
            start_date=year.start_date
        )

    with CaptureQueriesContext(connection) as large_queries:
        students_large = list(students_visible_to(teacher_user))
    q_large_count = len(large_queries.captured_queries)
    assert len(students_large) == 28

    assert q_small_count == q_large_count, (
        f"students_visible_to query count changed from {q_small_count} to {q_large_count}"
    )


@pytest.mark.django_db
def test_timetable_section_grid_constant_queries(perf_setup):
    """
    get_section_grid executes a constant number of queries (3 queries)
    regardless of whether the section has 1 entry or 20 entries.
    """
    year = perf_setup['year']
    shift = perf_setup['shift_m']
    shift.start_time = dtime(7, 30)
    shift.end_time = dtime(12, 30)
    shift.save()

    grade = perf_setup['grade']
    subj1 = perf_setup['subj1']
    subj2 = perf_setup['subj2']

    sec = Section.objects.create(name="Perf-Sec-1", grade_level=grade, academic_year=year, shift=shift)

    for w in range(5):
        TeachingDay.objects.update_or_create(weekday=w, defaults={'order': w, 'is_teaching': True})

    periods = []
    for p_idx in range(1, 5):
        p = Period.objects.create(
            shift=shift,
            name=f"Period {p_idx}",
            order=p_idx,
            start_time=dtime(7 + p_idx, 0),
            end_time=dtime(7 + p_idx, 45),
            kind=PeriodKind.LESSON
        )
        periods.append(p)

    teacher = StaffMember.objects.create(
        first_name="Grid",
        last_name="Teacher",
        staff_number="EMP-GRID-1",
        phone_number="+252615998101",
        gender="MALE",
        position=perf_setup['pos_teacher'],
        hire_date=date(2026, 1, 1),
        status=StaffStatus.ACTIVE
    )
    teacher.shifts.add(shift)

    assign_subject_teacher(sec, subj1, teacher, actor=perf_setup['admin'])

    # 1. Warm-up and test with 1 entry
    place_entry(sec, 0, periods[0], subj1, actor=perf_setup['admin'])
    with CaptureQueriesContext(connection) as queries_small:
        grid_small = get_section_grid(sec)
    q_small = len(queries_small.captured_queries)
    assert grid_small['total_entries'] == 1

    # 2. Add 8 more entries across different days and periods
    teacher2 = StaffMember.objects.create(
        first_name="Grid2",
        last_name="Teacher",
        staff_number="EMP-GRID-2",
        phone_number="+252615998102",
        gender="MALE",
        position=perf_setup['pos_teacher'],
        hire_date=date(2026, 1, 1),
        status=StaffStatus.ACTIVE
    )
    teacher2.shifts.add(shift)
    assign_subject_teacher(sec, subj2, teacher2, actor=perf_setup['admin'])

    for day_w in range(1, 4):
        for p_i in [0, 1]:
            place_entry(sec, day_w, periods[p_i], subj2, actor=perf_setup['admin'])

    with CaptureQueriesContext(connection) as queries_large:
        grid_large = get_section_grid(sec)
    q_large = len(queries_large.captured_queries)
    assert grid_large['total_entries'] == 7

    assert q_small == q_large, f"get_section_grid query count changed from {q_small} to {q_large}"
    assert q_small <= 3, f"get_section_grid exceeded expected constant queries: {q_small}"


@pytest.mark.django_db
def test_teacher_timetable_constant_queries(perf_setup):
    """
    get_teacher_timetable executes a constant number of queries
    regardless of how many entries the teacher teaches.
    """
    year = perf_setup['year']
    shift = perf_setup['shift_m']
    shift.start_time = dtime(7, 30)
    shift.end_time = dtime(12, 30)
    shift.save()

    grade = perf_setup['grade']
    subj = perf_setup['subj1']
    sec1 = Section.objects.create(name="TT-Sec-1", grade_level=grade, academic_year=year, shift=shift)
    sec2 = Section.objects.create(name="TT-Sec-2", grade_level=grade, academic_year=year, shift=shift)

    for w in range(5):
        TeachingDay.objects.update_or_create(weekday=w, defaults={'order': w, 'is_teaching': True})

    p1 = Period.objects.create(shift=shift, name="P1", order=1, start_time=dtime(8, 0), end_time=dtime(8, 45), kind=PeriodKind.LESSON)
    p2 = Period.objects.create(shift=shift, name="P2", order=2, start_time=dtime(9, 0), end_time=dtime(9, 45), kind=PeriodKind.LESSON)

    teacher = StaffMember.objects.create(
        first_name="TT",
        last_name="Teacher",
        staff_number="EMP-TT-1",
        phone_number="+252615998103",
        gender="MALE",
        position=perf_setup['pos_teacher'],
        hire_date=date(2026, 1, 1),
        status=StaffStatus.ACTIVE
    )
    teacher.shifts.add(shift)

    assign_subject_teacher(sec1, subj, teacher, actor=perf_setup['admin'])
    assign_subject_teacher(sec2, subj, teacher, actor=perf_setup['admin'])

    # 1 entry
    place_entry(sec1, 0, p1, subj, actor=perf_setup['admin'])
    with CaptureQueriesContext(connection) as q_small_ctx:
        res_small = get_teacher_timetable(teacher, year)
    q_small = len(q_small_ctx.captured_queries)
    assert res_small['total_periods'] == 1

    # Add 4 more entries
    place_entry(sec1, 1, p1, subj, actor=perf_setup['admin'])
    place_entry(sec1, 2, p1, subj, actor=perf_setup['admin'])
    place_entry(sec2, 0, p2, subj, actor=perf_setup['admin'])
    place_entry(sec2, 1, p2, subj, actor=perf_setup['admin'])

    with CaptureQueriesContext(connection) as q_large_ctx:
        res_large = get_teacher_timetable(teacher, year)
    q_large = len(q_large_ctx.captured_queries)
    assert res_large['total_periods'] == 5

    assert q_small == q_large, f"get_teacher_timetable query count changed from {q_small} to {q_large}"


@pytest.mark.django_db
def test_teacher_today_schedule_constant_queries(perf_setup):
    """
    get_teacher_today_schedule executes at most 2 queries.
    """
    year = perf_setup['year']
    shift = perf_setup['shift_m']
    shift.start_time = dtime(7, 30)
    shift.end_time = dtime(12, 30)
    shift.save()

    grade = perf_setup['grade']
    subj = perf_setup['subj1']
    sec = Section.objects.create(name="Today-Sec", grade_level=grade, academic_year=year, shift=shift)

    for w in range(5):
        TeachingDay.objects.update_or_create(weekday=w, defaults={'order': w, 'is_teaching': True})

    p1 = Period.objects.create(shift=shift, name="P1", order=1, start_time=dtime(8, 0), end_time=dtime(8, 45), kind=PeriodKind.LESSON)

    teacher = StaffMember.objects.create(
        first_name="Today",
        last_name="Teacher",
        staff_number="EMP-TODAY-1",
        phone_number="+252615998104",
        gender="MALE",
        position=perf_setup['pos_teacher'],
        hire_date=date(2026, 1, 1),
        status=StaffStatus.ACTIVE
    )
    teacher.shifts.add(shift)
    assign_subject_teacher(sec, subj, teacher, actor=perf_setup['admin'])
    place_entry(sec, 0, p1, subj, actor=perf_setup['admin'])

    from datetime import datetime
    from zoneinfo import ZoneInfo
    ref_dt = datetime(2026, 10, 5, 8, 30, tzinfo=ZoneInfo("Africa/Mogadishu"))  # Monday (0)

    with CaptureQueriesContext(connection) as q_ctx:
        schedule = get_teacher_today_schedule(teacher, reference_dt=ref_dt)
    assert len(q_ctx.captured_queries) <= 2
    assert schedule['is_teaching_day'] is True
    assert schedule['total_lessons'] == 1


@pytest.mark.django_db
def test_section_completeness_bounded_queries(perf_setup):
    """
    get_section_completeness executes in bounded constant queries.
    """
    year = perf_setup['year']
    shift = perf_setup['shift_m']
    shift.start_time = dtime(7, 30)
    shift.end_time = dtime(12, 30)
    shift.save()

    grade = perf_setup['grade']
    subj = perf_setup['subj1']
    sec = Section.objects.create(name="Comp-Sec", grade_level=grade, academic_year=year, shift=shift)

    set_subject_weekly_load(grade, subj, 5, actor=perf_setup['admin'])

    for w in range(5):
        TeachingDay.objects.update_or_create(weekday=w, defaults={'order': w, 'is_teaching': True})

    p1 = Period.objects.create(shift=shift, name="P1", order=1, start_time=dtime(8, 0), end_time=dtime(8, 45), kind=PeriodKind.LESSON)

    teacher = StaffMember.objects.create(
        first_name="Comp",
        last_name="Teacher",
        staff_number="EMP-COMP-1",
        phone_number="+252615998105",
        gender="MALE",
        position=perf_setup['pos_teacher'],
        hire_date=date(2026, 1, 1),
        status=StaffStatus.ACTIVE
    )
    teacher.shifts.add(shift)
    assign_subject_teacher(sec, subj, teacher, actor=perf_setup['admin'])

    # Measure with 0 entries
    with CaptureQueriesContext(connection) as q_0:
        get_section_completeness(sec)
    c_0 = len(q_0.captured_queries)

    # Place 1 entry
    place_entry(sec, 0, p1, subj, actor=perf_setup['admin'])
    with CaptureQueriesContext(connection) as q_1:
        get_section_completeness(sec)
    c_1 = len(q_1.captured_queries)

    assert c_0 == c_1, f"get_section_completeness queries changed from {c_0} to {c_1}"


@pytest.mark.django_db
def test_teacher_weekly_load_constant_queries(perf_setup):
    """
    get_teacher_weekly_load executes in constant queries (at most 2 queries)
    regardless of how many teachers or entries exist in the academic year.
    """
    year = perf_setup['year']
    with CaptureQueriesContext(connection) as q_ctx:
        workloads = get_teacher_weekly_load(year)
    q_count = len(q_ctx.captured_queries)
    assert q_count <= 2, f"get_teacher_weekly_load used {q_count} queries (expected <= 2)"


@pytest.mark.django_db
def test_attendance_performance_constant_queries(perf_setup):
    """
    Ensures attendance reporting and selector endpoints maintain strict constant query budgets:
    - school_day_dashboard <= 12
    - section_day_view <= 8
    - section_range_summary <= 8
    - student_attendance <= 6
    - concerns <= 8
    """
    from apps.attendance.models import AttendanceSession, AttendanceRecord, AttendanceStatus, SessionStatus
    from apps.attendance.selectors import (
        school_day_dashboard, section_day_view, section_range_summary,
        student_attendance, concerns
    )

    year = perf_setup['year']
    shift = perf_setup['shift_m']
    admin = perf_setup['admin']

    # Set up teaching days
    for day in range(7):
        TeachingDay.objects.update_or_create(weekday=day, defaults={'is_teaching': day in (0, 1, 2, 3, 4)})

    gl = GradeLevel.objects.create(name="Grade 7", short_code="G7", order=7)
    sec = Section.objects.create(name="7A", grade_level=gl, academic_year=year, shift=shift, capacity=40)

    staff = StaffMember.objects.create(
        staff_number="PERF-ATT-001",
        first_name="Perf",
        last_name="Teacher",
        gender="MALE",
        phone_number="+252618999999",
        position=perf_setup['pos_teacher'],
        hire_date=date(2026, 1, 1),
        status=StaffStatus.ACTIVE
    )

    ClassTeacherAssignment.objects.create(
        section=sec,
        staff=staff,
        is_active=True,
        created_by=admin
    )

    # Students & enrollments
    students = []
    for i in range(10):
        stu = Student.objects.create(
            first_name=f"Stu{i}",
            last_name="Test",
            admission_number=f"ADM-PERF-{i}",
            date_of_birth=date(2012, 1, 1),
            gender="MALE",
            status="ACTIVE"
        )
        Enrollment.objects.create(student=stu, section=sec, academic_year=year, start_date=date(2026, 9, 1), status="ENROLLED")
        students.append(stu)

    test_date = date(2026, 10, 5)

    # Seed 3 submitted sessions across dates
    for d_offset in range(3):
        d = test_date - datetime.timedelta(days=d_offset * 7)
        sess = AttendanceSession.objects.create(
            section=sec,
            date=d,
            opened_by=admin,
            status=SessionStatus.SUBMITTED,
            roster_count=10,
            present_count=8,
            absent_count=1,
            late_count=1,
            excused_count=0
        )
        for stu in students:
            AttendanceRecord.objects.create(
                session=sess,
                student=stu,
                status=AttendanceStatus.PRESENT,
                marked_by=admin
            )

    # 1. school_day_dashboard <= 12
    with CaptureQueriesContext(connection) as q_ctx:
        dash_data = school_day_dashboard(date=test_date)
    assert len(q_ctx.captured_queries) <= 12, f"school_day_dashboard used {len(q_ctx.captured_queries)} queries (expected <= 12)"

    # 2. section_day_view <= 8
    with CaptureQueriesContext(connection) as q_ctx:
        view_data = section_day_view(sec, test_date, requesting_user=admin)
    assert len(q_ctx.captured_queries) <= 8, f"section_day_view used {len(q_ctx.captured_queries)} queries (expected <= 8)"

    # 3. section_range_summary <= 8
    start_d = test_date - datetime.timedelta(days=30)
    with CaptureQueriesContext(connection) as q_ctx:
        sum_data = section_range_summary(sec, start=start_d, end=test_date)
    assert len(q_ctx.captured_queries) <= 8, f"section_range_summary used {len(q_ctx.captured_queries)} queries (expected <= 8)"

    # 4. student_attendance <= 6
    with CaptureQueriesContext(connection) as q_ctx:
        stu_data = student_attendance(students[0], start=start_d, end=test_date, requesting_user=admin)
    assert len(q_ctx.captured_queries) <= 6, f"student_attendance used {len(q_ctx.captured_queries)} queries (expected <= 6)"

    # 5. concerns <= 8
    with CaptureQueriesContext(connection) as q_ctx:
        concerns_data = concerns(filters={'shift': shift.id})
    assert len(q_ctx.captured_queries) <= 8, f"concerns used {len(q_ctx.captured_queries)} queries (expected <= 8)"


