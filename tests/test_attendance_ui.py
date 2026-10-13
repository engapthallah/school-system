import pytest
from datetime import date, timedelta
from django.urls import reverse
from django.test import Client

from apps.accounts.models import User, Role, AuthEvent
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift
from apps.staff.models import StaffMember, Position, ClassTeacherAssignment, SubjectTeacherAssignment
from apps.students.models import Student, Enrollment, Guardian, StudentGuardian
from apps.attendance.models import (
    AttendanceStatus, SessionStatus, SchoolClosure,
    AttendanceSession, AttendanceRecord
)
from apps.attendance.services import open_session, mark_student, submit_session, create_closure
from apps.core.models import AuditEvent


@pytest.fixture
def test_setup(db):
    ay = AcademicYear.objects.create(
        name="2026-2027",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 6, 30),
        is_current=True,
        is_active=True
    )
    shift = Shift.objects.create(name="Morning", code="MORN", start_time="08:00", end_time="13:00")
    gl = GradeLevel.objects.create(name="Grade 10", short_code="G10", order=10)
    sec = Section.objects.create(name="Section A", grade_level=gl, academic_year=ay, shift=shift, capacity=40)

    # Set up teaching days
    from apps.timetable.models import TeachingDay
    for day in range(7):
        TeachingDay.objects.update_or_create(weekday=day, defaults={'is_teaching': day in (0, 1, 2, 3, 4)})

    role_admin, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    role_ht, _ = Role.objects.get_or_create(code=RoleCode.HEAD_TEACHER, defaults={'name': 'Head Teacher'})
    role_teacher, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})
    role_reg, _ = Role.objects.get_or_create(code=RoleCode.REGISTRAR, defaults={'name': 'Registrar'})
    role_acc, _ = Role.objects.get_or_create(code=RoleCode.ACCOUNTANT, defaults={'name': 'Accountant'})
    role_parent, _ = Role.objects.get_or_create(code=RoleCode.PARENT, defaults={'name': 'Parent'})

    admin_user = User.objects.create_user(phone_number="+252610000001", password="password123", first_name="Admin", last_name="User")
    admin_user.roles.add(role_admin)

    ht_user = User.objects.create_user(phone_number="+252610000002", password="password123", first_name="Head", last_name="Teacher")
    ht_user.roles.add(role_ht)

    teacher_user = User.objects.create_user(phone_number="+252610000003", password="password123", first_name="Class", last_name="Teacher")
    teacher_user.roles.add(role_teacher)

    other_teacher_user = User.objects.create_user(phone_number="+252610000004", password="password123", first_name="Other", last_name="Teacher")
    other_teacher_user.roles.add(role_teacher)

    reg_user = User.objects.create_user(phone_number="+252610000005", password="password123", first_name="Reg", last_name="User")
    reg_user.roles.add(role_reg)

    acc_user = User.objects.create_user(phone_number="+252610000006", password="password123", first_name="Acc", last_name="User")
    acc_user.roles.add(role_acc)

    parent_user = User.objects.create_user(phone_number="+252610000007", password="password123", first_name="Parent", last_name="User")
    parent_user.roles.add(role_parent)

    from apps.staff.models import StaffCategory
    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title="Teacher", category=cat_teach, default_role_code=RoleCode.TEACHER)
    staff = StaffMember.objects.create(
        staff_number="STF-2026-0001",
        user=teacher_user,
        position=pos,
        first_name="Class",
        last_name="Teacher",
        gender="FEMALE",
        phone_number="+252610000003",
        hire_date=date(2026, 1, 1)
    )
    ClassTeacherAssignment.objects.create(section=sec, staff=staff, is_active=True, created_by=admin_user)

    other_staff = StaffMember.objects.create(
        staff_number="STF-2026-0002",
        user=other_teacher_user,
        position=pos,
        first_name="Other",
        last_name="Teacher",
        gender="MALE",
        phone_number="+252610000004",
        hire_date=date(2026, 1, 1)
    )

    # Students
    stu1 = Student.objects.create(
        first_name="Ahmed",
        last_name="Ali",
        admission_number="STU-001",
        date_of_birth=date(2010, 1, 1),
        status="ACTIVE",
        gender="MALE"
    )
    Enrollment.objects.create(student=stu1, section=sec, academic_year=ay, start_date=date(2026, 9, 1), status="ENROLLED")

    stu2 = Student.objects.create(
        first_name="Hassan",
        last_name="Farah",
        admission_number="=STU-002",
        date_of_birth=date(2010, 2, 2),
        status="ACTIVE",
        gender="MALE"
    )
    Enrollment.objects.create(student=stu2, section=sec, academic_year=ay, start_date=date(2026, 9, 1), status="ENROLLED")

    # Guardian for stu1
    guardian = Guardian.objects.create(user=parent_user, full_name="Parent User", phone_number="+252610000007")
    StudentGuardian.objects.create(student=stu1, guardian=guardian, relationship="FATHER", is_primary_contact=True)

    return {
        'academic_year': ay,
        'shift': shift,
        'section': sec,
        'admin_user': admin_user,
        'ht_user': ht_user,
        'teacher_user': teacher_user,
        'other_teacher_user': other_teacher_user,
        'reg_user': reg_user,
        'acc_user': acc_user,
        'parent_user': parent_user,
        'student1': stu1,
        'student2': stu2,
    }


@pytest.mark.django_db
def test_dashboard_permissions(test_setup):
    client = Client()
    dash_url = reverse('attendance:dashboard')

    # Anonymous redirects to login
    resp = client.get(dash_url)
    assert resp.status_code == 302
    assert '/accounts/login' in resp.url

    # Accountant gets 403 and AuthEvent is logged
    client.force_login(test_setup['acc_user'])
    resp = client.get(dash_url)
    assert resp.status_code == 403
    assert AuthEvent.objects.filter(user=test_setup['acc_user'], event_type=AuthEvent.EVENT_PERMISSION_DENIED).exists()

    # Parent gets 403 and AuthEvent is logged
    client.force_login(test_setup['parent_user'])
    resp = client.get(dash_url)
    assert resp.status_code == 403
    assert AuthEvent.objects.filter(user=test_setup['parent_user'], event_type=AuthEvent.EVENT_PERMISSION_DENIED).exists()

    # Teacher gets 403 on admin dashboard
    client.force_login(test_setup['teacher_user'])
    resp = client.get(dash_url)
    assert resp.status_code == 403

    # Registrar gets 200
    client.force_login(test_setup['reg_user'])
    resp = client.get(dash_url)
    assert resp.status_code == 200

    # Admin gets 200
    client.force_login(test_setup['admin_user'])
    resp = client.get(dash_url)
    assert resp.status_code == 200


@pytest.mark.django_db
def test_teacher_today_view(test_setup):
    client = Client()
    today_url = reverse('attendance:today')

    # Teacher gets 200 and sees assigned class section
    client.force_login(test_setup['teacher_user'])
    resp = client.get(today_url)
    assert resp.status_code == 200
    assert "Section A" in resp.content.decode()

    # Accountant gets 403
    client.force_login(test_setup['acc_user'])
    resp = client.get(today_url)
    assert resp.status_code == 403


@pytest.mark.django_db
def test_take_attendance_page_and_marking(test_setup, monkeypatch):
    client = Client()
    sec = test_setup['section']
    # Freeze date to a weekday
    test_date = date(2026, 10, 5)
    monkeypatch.setattr('apps.core.clock.get_today', lambda: test_date)

    take_url = reverse('attendance:take', kwargs={'section_id': sec.id, 'date_str': test_date.isoformat()})

    # Assigned teacher accesses take page -> 200, NO writes on GET (Step 4)
    client.force_login(test_setup['teacher_user'])
    resp = client.get(take_url)
    assert resp.status_code == 200
    assert not AttendanceSession.objects.filter(section=sec, date=test_date).exists()

    # HTMX Mark single student ABSENT -> lazily creates session on first tap
    mark_url = reverse('attendance:mark_student', kwargs={'section_id': sec.id, 'date_str': test_date.isoformat()})
    resp = client.post(mark_url, {
        'student_id': str(test_setup['student1'].id),
        'status': 'ABSENT',
        'note': ''
    }, HTTP_HX_REQUEST='true')
    assert resp.status_code == 200
    session = AttendanceSession.objects.get(section=sec, date=test_date)
    rec1 = session.records.get(student=test_setup['student1'])
    assert rec1.status == AttendanceStatus.ABSENT

    # HTMX Mark single student EXCUSED without note fails
    resp = client.post(mark_url, {
        'student_id': str(test_setup['student1'].id),
        'status': 'EXCUSED',
        'note': ''
    }, HTTP_HX_REQUEST='true')
    assert resp.status_code == 400

    # HTMX Mark EXCUSED with note succeeds
    resp = client.post(mark_url, {
        'student_id': str(test_setup['student1'].id),
        'status': 'EXCUSED',
        'note': 'Doctor consultation'
    }, HTTP_HX_REQUEST='true')
    assert resp.status_code == 200
    rec1.refresh_from_db()
    assert rec1.status == AttendanceStatus.EXCUSED
    assert rec1.note == 'Doctor consultation'

    # Mark All ABSENT
    mark_all_url = reverse('attendance:mark_all', kwargs={'section_id': sec.id, 'date_str': test_date.isoformat()})
    resp = client.post(mark_all_url, {'status': 'ABSENT'}, HTTP_HX_REQUEST='true')
    assert resp.status_code == 200
    for r in session.records.all():
        assert r.status == AttendanceStatus.ABSENT

    # Submit Session
    submit_url = reverse('attendance:submit', kwargs={'section_id': sec.id, 'date_str': test_date.isoformat()})
    resp = client.post(submit_url)
    assert resp.status_code == 302
    session.refresh_from_db()
    assert session.status == SessionStatus.SUBMITTED
    assert session.submitted_by == test_setup['teacher_user']

    # Unassigned teacher cannot mark on this section
    client.force_login(test_setup['other_teacher_user'])
    resp = client.post(mark_url, {
        'student_id': str(test_setup['student1'].id),
        'status': 'PRESENT',
    })
    assert resp.status_code == 403


@pytest.mark.django_db
def test_corrections_workflow(test_setup, monkeypatch):
    client = Client()
    sec = test_setup['section']
    test_date = date(2026, 10, 5)
    monkeypatch.setattr('apps.core.clock.get_today', lambda: test_date)

    session = open_session(sec, test_date, test_setup['teacher_user'])
    rec = mark_student(session, test_setup['student1'], AttendanceStatus.PRESENT, '', test_setup['teacher_user'])
    submit_session(session, test_setup['teacher_user'])

    correct_url = reverse('attendance:correct_record', kwargs={'record_id': rec.id})

    # Teacher corrects record within edit window
    client.force_login(test_setup['teacher_user'])
    resp = client.post(correct_url, {
        'status': 'ABSENT',
        'note': '',
        'reason': 'Student left early due to illness'
    }, HTTP_HX_REQUEST='true')
    assert resp.status_code == 200
    rec.refresh_from_db()
    assert rec.status == AttendanceStatus.ABSENT
    assert AuditEvent.objects.filter(event_type="attendance.record_corrected", object_id=str(rec.id)).count() == 1

    # Missing reason fails
    resp = client.post(correct_url, {
        'status': 'PRESENT',
        'note': '',
        'reason': ''
    }, HTTP_HX_REQUEST='true')
    assert resp.status_code == 400


@pytest.mark.django_db
def test_csv_exports_and_formula_injection(test_setup, monkeypatch):
    client = Client()
    sec = test_setup['section']
    test_date = date(2026, 10, 5)
    monkeypatch.setattr('apps.core.clock.get_today', lambda: test_date)

    session = open_session(sec, test_date, test_setup['teacher_user'])
    submit_session(session, test_setup['teacher_user'])

    report_csv_url = reverse('attendance:section_report_csv', kwargs={'section_id': sec.id})
    concerns_csv_url = reverse('attendance:concerns_csv')

    # Teacher cannot export CSV (requires attendance.export)
    client.force_login(test_setup['teacher_user'])
    resp = client.get(report_csv_url)
    assert resp.status_code == 403

    # Admin exports section CSV
    client.force_login(test_setup['admin_user'])
    resp = client.get(report_csv_url)
    assert resp.status_code == 200
    assert resp['Content-Type'] == 'text/csv; charset=utf-8'
    csv_content = resp.content.decode()

    # Check formula injection neutralization on student2 (admission_number = "=STU-002")
    assert "'=STU-002" in csv_content

    # Check AuditEvent recorded
    assert AuditEvent.objects.filter(event_type='attendance.section_exported_csv').exists()

    # Concerns CSV export
    resp = client.get(concerns_csv_url)
    assert resp.status_code == 200
    assert AuditEvent.objects.filter(event_type='attendance.concerns_exported_csv').exists()


@pytest.mark.django_db
def test_closures_ui(test_setup):
    client = Client()
    closures_url = reverse('attendance:closures')

    # Teacher cannot manage closures
    client.force_login(test_setup['teacher_user'])
    resp = client.get(closures_url)
    assert resp.status_code == 403

    # Admin creates closure
    client.force_login(test_setup['admin_user'])
    resp = client.post(closures_url, {
        'start_date': '2026-11-10',
        'end_date': '2026-11-11',
        'reason': 'National Election Day',
    })
    assert resp.status_code == 302
    assert SchoolClosure.objects.filter(reason='National Election Day', is_active=True).exists()

    # Deactivate closure
    closure = SchoolClosure.objects.get(reason='National Election Day')
    deactivate_url = reverse('attendance:closure_deactivate', kwargs={'closure_id': closure.id})
    resp = client.post(deactivate_url)
    assert resp.status_code == 302
    closure.refresh_from_db()
    assert not closure.is_active


@pytest.mark.django_db
def test_student_attendance_tab(test_setup, monkeypatch):
    client = Client()
    stu1 = test_setup['student1']
    test_date = date(2026, 10, 5)
    monkeypatch.setattr('apps.core.clock.get_today', lambda: test_date)

    session = open_session(test_setup['section'], test_date, test_setup['teacher_user'])
    submit_session(session, test_setup['teacher_user'])

    tab_url = reverse('attendance:student_attendance_tab', kwargs={'student_id': stu1.id})

    # Parent of stu1 can view
    client.force_login(test_setup['parent_user'])
    resp = client.get(tab_url)
    assert resp.status_code == 200
    assert "Daily Attendance Records" in resp.content.decode()

    # Unrelated parent gets 403
    other_parent = User.objects.create_user(phone_number="+252610000099", password="pw")
    role_parent = Role.objects.get(code=RoleCode.PARENT)
    other_parent.roles.add(role_parent)
    client.force_login(other_parent)
    resp = client.get(tab_url)
    assert resp.status_code == 403
