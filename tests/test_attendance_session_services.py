import datetime
import pytest
from django.core.exceptions import ValidationError, PermissionDenied
from django.urls import reverse

from apps.accounts.models import Role, User
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift
from apps.attendance.models import (
    AttendanceSession,
    AttendanceRecord,
    AttendanceStatus,
    SessionStatus,
)
from apps.attendance.services import (
    open_session,
    refresh_roster,
    mark_student,
    mark_all,
    submit_session,
    StaleSaveError,
)
from apps.core.models import AuditEvent
from apps.staff.models import StaffMember, Position, StaffCategory, ClassTeacherAssignment
from apps.students.models import Student, Enrollment, StudentStatus
from apps.timetable.models import TeachingDay


@pytest.fixture
def session_setup(db):
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    ht_role, _ = Role.objects.get_or_create(code=RoleCode.HEAD_TEACHER, defaults={'name': 'Head Teacher'})
    teacher_role, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})

    admin_user = User.objects.create_user(phone_number='+252615000101', password='Password123!', first_name='Adm', last_name='User')
    admin_user.roles.add(admin_role)

    ht_user = User.objects.create_user(phone_number='+252615000102', password='Password123!', first_name='Head', last_name='Teacher')
    ht_user.roles.add(ht_role)

    ct_user = User.objects.create_user(phone_number='+252615000103', password='Password123!', first_name='Class', last_name='Teacher')
    ct_user.roles.add(teacher_role)

    other_teacher = User.objects.create_user(phone_number='+252615000104', password='Password123!', first_name='Other', last_name='Teacher')
    other_teacher.roles.add(teacher_role)

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title='Teacher', category=cat_teach, default_role_code=RoleCode.TEACHER)
    ct_staff = StaffMember.objects.create(
        staff_number='STF-2026-0010',
        first_name='Class',
        last_name='Teacher',
        gender='FEMALE',
        phone_number='+252615000103',
        hire_date=datetime.date(2026, 1, 1),
        position=pos,
        user=ct_user
    )

    shift = Shift.objects.create(name='Morning', code='MORN', start_time='07:30', end_time='12:30')
    year = AcademicYear.objects.create(
        name='2026-2027',
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2027, 6, 30),
        is_active=True
    )
    grade = GradeLevel.objects.create(name='Grade 1', short_code='G1', order=1)
    section = Section.objects.create(
        name='Grade 1A',
        grade_level=grade,
        academic_year=year,
        shift=shift,
        capacity=35
    )

    ClassTeacherAssignment.objects.create(
        section=section,
        staff=ct_staff,
        start_date=datetime.date(2026, 9, 1),
        is_active=True,
        created_by=admin_user
    )

    # Set up teaching days
    for day in range(7):
        TeachingDay.objects.update_or_create(weekday=day, defaults={'is_teaching': day in (0, 1, 2, 3, 4)})

    # Enrolled students
    s1 = Student.objects.create(
        first_name='Amina',
        last_name='Abdi',
        admission_number='ADM-2026-0011',
        date_of_birth=datetime.date(2018, 1, 1),
        gender='FEMALE',
        status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(student=s1, section=section, academic_year=year, start_date=datetime.date(2026, 9, 1))

    s2 = Student.objects.create(
        first_name='Bilal',
        last_name='Barkhad',
        admission_number='ADM-2026-0012',
        date_of_birth=datetime.date(2018, 2, 2),
        gender='MALE',
        status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(student=s2, section=section, academic_year=year, start_date=datetime.date(2026, 9, 1))

    return {
        'admin_user': admin_user,
        'ht_user': ht_user,
        'ct_user': ct_user,
        'other_teacher': other_teacher,
        'section': section,
        's1': s1,
        's2': s2,
    }


def test_open_session_lifecycle_and_idempotence(session_setup, monkeypatch):
    section = session_setup['section']
    ct_user = session_setup['ct_user']
    admin_user = session_setup['admin_user']
    other_teacher = session_setup['other_teacher']

    # Freeze today to 2026-10-15 (Thursday)
    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)

    # Unauthorized teacher cannot open session
    with pytest.raises(PermissionDenied):
        open_session(section, today, actor=other_teacher)

    # Class teacher opens session
    session = open_session(section, today, actor=ct_user)
    assert session.id is not None
    assert session.status == SessionStatus.DRAFT
    assert session.roster_count == 2
    assert session.present_count == 0
    assert session.absent_count == 0
    assert session.on_behalf is False
    assert session.taken_by_staff is not None

    # Check records: zero records created on open; records created per-student on tap
    records = AttendanceRecord.objects.filter(session=session)
    assert records.count() == 0

    # Check AuditEvent
    audit = AuditEvent.objects.filter(event_type="attendance.session_opened", object_id=str(session.pk)).first()
    assert audit is not None
    assert audit.actor_id == ct_user.id
    assert audit.metadata["roster_count"] == 2

    # Idempotent: opening again returns the existing session without error
    session_again = open_session(section, today, actor=ct_user)
    assert session_again.id == session.id


def test_refresh_roster(session_setup, monkeypatch):
    section = session_setup['section']
    ct_user = session_setup['ct_user']
    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)

    session = open_session(section, today, actor=ct_user)
    assert session.roster_count == 2

    # Enroll a 3rd student
    s3 = Student.objects.create(
        first_name='Canab',
        last_name='Cali',
        admission_number='ADM-2026-0013',
        date_of_birth=datetime.date(2018, 3, 3),
        gender='FEMALE',
        status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(student=s3, section=section, academic_year=section.academic_year, start_date=datetime.date(2026, 9, 1))

    # Refresh roster
    added = refresh_roster(session, actor=ct_user)
    assert added == 1

    session.refresh_from_db()
    assert session.roster_count == 3
    assert session.present_count == 0
    # Untapped students do not have records created
    assert not AttendanceRecord.objects.filter(session=session, student=s3).exists()

    audit = AuditEvent.objects.filter(event_type="attendance.roster_refreshed", object_id=str(session.pk)).first()
    assert audit is not None
    assert audit.metadata["added_count"] == 1


def test_mark_student_and_mark_all(session_setup, monkeypatch):
    section = session_setup['section']
    ct_user = session_setup['ct_user']
    s1 = session_setup['s1']
    s2 = session_setup['s2']
    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)

    session = open_session(section, today, actor=ct_user)

    # 1. Mark student ABSENT
    mark_student(session, s1, AttendanceStatus.ABSENT, '', actor=ct_user)
    session.refresh_from_db()
    assert session.present_count == 0
    assert session.absent_count == 1

    # 2. Mark student EXCUSED without note fails
    with pytest.raises(ValidationError) as exc:
        mark_student(session, s2, AttendanceStatus.EXCUSED, '', actor=ct_user)
    assert "requires an explanatory note" in str(exc.value)

    # 3. Mark student EXCUSED with note succeeds
    mark_student(session, s2, AttendanceStatus.EXCUSED, 'Family bereavement', actor=ct_user)
    session.refresh_from_db()
    assert session.excused_count == 1
    assert session.present_count == 0
    assert session.absent_count == 1

    # 4. Mark all EXCUSED fails
    with pytest.raises(ValidationError) as exc:
        mark_all(session, AttendanceStatus.EXCUSED, actor=ct_user)
    assert "not allowed for bulk marking" in str(exc.value)

    # 5. Mark all ABSENT succeeds and audits
    affected = mark_all(session, AttendanceStatus.ABSENT, actor=ct_user)
    assert affected == 2
    session.refresh_from_db()
    assert session.absent_count == 2
    assert session.present_count == 0
    assert session.excused_count == 0
    assert AuditEvent.objects.filter(event_type="attendance.mark_all", object_id=str(session.pk)).exists()


def test_submit_session_and_locking(session_setup, monkeypatch):
    section = session_setup['section']
    ct_user = session_setup['ct_user']
    admin_user = session_setup['admin_user']
    s1 = session_setup['s1']
    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)

    session = open_session(section, today, actor=ct_user)
    mark_all(session, AttendanceStatus.PRESENT, actor=ct_user)

    # Submit by class teacher
    submitted_session, msg = submit_session(session, actor=ct_user)
    assert submitted_session.status == SessionStatus.SUBMITTED
    assert submitted_session.on_behalf is False
    assert submitted_session.submitted_by == ct_user
    assert submitted_session.submitted_at is not None

    # Audit row exists with counts
    audit = AuditEvent.objects.filter(event_type="attendance.session_submitted", object_id=str(session.pk)).first()
    assert audit is not None
    assert audit.metadata["roster_count"] == 2
    assert audit.metadata["present_count"] == 2

    # Second submit returns cleanly without error
    sub2, msg2 = submit_session(session, actor=ct_user)
    assert "already been submitted" in msg2.lower()

    # Direct marking on submitted session fails
    with pytest.raises(ValidationError):
        mark_student(session, s1, AttendanceStatus.ABSENT, '', actor=ct_user)

    # Mark all on submitted session fails
    with pytest.raises(ValidationError):
        mark_all(session, AttendanceStatus.PRESENT, actor=ct_user)

    # Refresh roster on submitted session fails
    with pytest.raises(ValidationError):
        refresh_roster(session, actor=ct_user)


def test_admin_take_on_behalf(session_setup, monkeypatch):
    section = session_setup['section']
    admin_user = session_setup['admin_user']
    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)

    session = open_session(section, today, actor=admin_user)
    assert session.on_behalf is True

    sub, msg = submit_session(session, actor=admin_user)
    assert sub.status == SessionStatus.SUBMITTED
    assert sub.on_behalf is True
    assert sub.submitted_by == admin_user


@pytest.mark.django_db(transaction=True)
def test_concurrent_open_session_creates_single_session(session_setup, monkeypatch):
    import concurrent.futures
    from django.db import connection

    section = session_setup['section']
    admin_user = session_setup['admin_user']
    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)

    results = []
    errors = []

    def run_open():
        connection.close()
        try:
            sec = Section.objects.get(pk=section.pk)
            user = User.objects.get(pk=admin_user.pk)
            sess = open_session(sec, today, actor=user)
            results.append(sess)
        except Exception as e:
            errors.append(e)
        finally:
            connection.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        f1 = executor.submit(run_open)
        f2 = executor.submit(run_open)
        concurrent.futures.wait([f1, f2])

    assert len(errors) == 0
    assert len(results) == 2
    # Both returned sessions should be identical in database
    assert results[0].pk == results[1].pk
    assert AttendanceSession.objects.filter(section=section, date=today).count() == 1


def test_attendance_session_direct_create_auto_populates_shift_and_academic_year(session_setup):
    """
    Test that AttendanceSession.objects.create() directly (without passing shift and academic_year)
    auto-populates shift and academic_year from section.
    Also tests that passing mismatched shift or academic_year raises ValidationError.
    """
    section = session_setup['section']
    admin_user = session_setup['admin_user']
    test_date = datetime.date(2026, 10, 20)

    # Direct create without shift and academic_year
    session = AttendanceSession.objects.create(
        section=section,
        date=test_date,
        opened_by=admin_user,
        status=SessionStatus.DRAFT
    )
    assert session.shift_id == section.shift_id
    assert session.academic_year_id == section.academic_year_id

    # Creating with mismatched shift raises ValidationError
    other_shift = Shift.objects.create(name='Afternoon Shift', code='AFT_TEST', start_time='13:00', end_time='17:30')
    with pytest.raises(ValidationError, match="shift must match section shift"):
        AttendanceSession.objects.create(
            section=section,
            shift=other_shift,
            date=datetime.date(2026, 10, 21),
            opened_by=admin_user,
            status=SessionStatus.DRAFT
        )

    # Creating with mismatched academic_year raises ValidationError
    other_ay = AcademicYear.objects.create(
        name='2027-2028',
        start_date=datetime.date(2027, 9, 1),
        end_date=datetime.date(2028, 6, 30)
    )
    with pytest.raises(ValidationError, match="academic_year must match section academic_year"):
        AttendanceSession.objects.create(
            section=section,
            academic_year=other_ay,
            date=datetime.date(2026, 10, 22),
            opened_by=admin_user,
            status=SessionStatus.DRAFT
        )


@pytest.mark.django_db(transaction=True)
def test_two_thread_first_tap_concurrent_creation(session_setup, monkeypatch):
    """Two threads concurrently tap two different students for a session that does not yet exist.

    Validates:
    - Exactly one AttendanceSession is created.
    - Exactly two AttendanceRecord rows are created (one for each tapped student).
    - Untapped students have 0 records and no status defaults.
    - Counters reflect exactly the tapped statuses.
    """
    import concurrent.futures
    from django.db import connection

    section = session_setup['section']
    ct_user = session_setup['ct_user']
    s1 = session_setup['s1']
    s2 = session_setup['s2']

    # Enroll a 3rd student who remains untapped
    s3 = Student.objects.create(
        first_name='Untapped',
        last_name='Student',
        admission_number='ADM-2026-9999',
        date_of_birth=datetime.date(2018, 5, 5),
        gender='FEMALE',
        status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s3,
        section=section,
        academic_year=section.academic_year,
        start_date=datetime.date(2026, 9, 1)
    )

    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.views.get_today', lambda: today)

    # Verify session does not exist before taps
    assert AttendanceSession.objects.filter(section=section, date=today).count() == 0

    results = []
    errors = []

    def tap_student(student_id, status_val):
        connection.close()
        try:
            sec = Section.objects.get(pk=section.pk)
            stu = Student.objects.get(pk=student_id)
            user = User.objects.get(pk=ct_user.pk)
            # Simulate the first-tap flow: get session or open it, then mark student
            sess = AttendanceSession.objects.filter(section=sec, date=today).first()
            if not sess:
                sess = open_session(sec, today, actor=user)
            rec = mark_student(sess, stu, status_val, note='', actor=user)
            results.append(rec)
        except Exception as e:
            errors.append(e)
        finally:
            connection.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        f1 = executor.submit(tap_student, s1.id, AttendanceStatus.PRESENT)
        f2 = executor.submit(tap_student, s2.id, AttendanceStatus.LATE)
        concurrent.futures.wait([f1, f2])

    assert len(errors) == 0, f"Thread errors occurred: {errors}"
    assert len(results) == 2

    # Exactly 1 AttendanceSession was created
    sessions = AttendanceSession.objects.filter(section=section, date=today)
    assert sessions.count() == 1
    session = sessions.first()
    assert session.status == SessionStatus.DRAFT

    # Only s1 and s2 have records; s3 has NO record and NO status default
    records = AttendanceRecord.objects.filter(session=session)
    assert records.count() == 2
    record_student_ids = set(records.values_list('student_id', flat=True))
    assert s1.id in record_student_ids
    assert s2.id in record_student_ids
    assert s3.id not in record_student_ids

    # Statuses match taps
    r1 = records.get(student=s1)
    r2 = records.get(student=s2)
    assert r1.status == AttendanceStatus.PRESENT
    assert r2.status == AttendanceStatus.LATE

    # Counters reflect 3 in roster, 1 present, 1 late, 0 absent, 0 excused
    session.refresh_from_db()
    assert session.roster_count == 3
    assert session.present_count == 1
    assert session.late_count == 1
    assert session.absent_count == 0
    assert session.excused_count == 0


def test_no_writes_on_get_audit(session_setup, client, monkeypatch):
    """Verify GET requests to take screen, dashboard, and student profile never create sessions or records."""
    section = session_setup['section']
    ct_user = session_setup['ct_user']
    admin_user = session_setup['admin_user']
    s1 = session_setup['s1']
    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.views.get_today', lambda: today)

    # 1. Take Attendance screen via GET as class teacher
    client.force_login(ct_user)
    take_url = reverse('attendance:take', kwargs={'section_id': section.id, 'date_str': '2026-10-15'})
    resp = client.get(take_url)
    assert resp.status_code == 200

    # Assert 0 sessions, 0 records, 0 audit events
    assert AttendanceSession.objects.count() == 0
    assert AttendanceRecord.objects.count() == 0
    assert AuditEvent.objects.filter(event_type__startswith="attendance.").count() == 0

    # 2. Main Dashboard via GET as admin
    client.force_login(admin_user)
    dash_url = reverse('attendance:dashboard')
    resp2 = client.get(dash_url + '?date=2026-10-15')
    assert resp2.status_code == 200
    assert AttendanceSession.objects.count() == 0
    assert AttendanceRecord.objects.count() == 0
    assert AuditEvent.objects.filter(event_type__startswith="attendance.").count() == 0

    # 3. Student Attendance summary tab via GET
    stu_url = reverse('attendance:student_attendance_tab', kwargs={'student_id': s1.id})
    resp3 = client.get(stu_url)
    assert resp3.status_code == 200
    assert AttendanceSession.objects.count() == 0
    assert AttendanceRecord.objects.count() == 0
    assert AuditEvent.objects.filter(event_type__startswith="attendance.").count() == 0


def test_version_increments_and_stale_save_service(session_setup, monkeypatch):
    """Test version increments on mutations and StaleSaveError when expected_version does not match."""
    section = session_setup['section']
    ct_user = session_setup['ct_user']
    s1 = session_setup['s1']
    s2 = session_setup['s2']
    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)

    session = open_session(section, today, ct_user)
    assert session.version == 1

    # mark_student with expected_version=1 succeeds and increments to 2
    rec1 = mark_student(session, s1, AttendanceStatus.PRESENT, "", ct_user, expected_version=1)
    session.refresh_from_db()
    assert session.version == 2

    # mark_student with stale expected_version=1 fails with StaleSaveError
    with pytest.raises(StaleSaveError) as exc_info:
        mark_student(session, s2, AttendanceStatus.ABSENT, "", ct_user, expected_version=1)
    assert "Expected version 1, found 2" in str(exc_info.value)

    # mark_student with correct expected_version=2 succeeds and increments to 3
    rec2 = mark_student(session, s2, AttendanceStatus.ABSENT, "", ct_user, expected_version=2)
    session.refresh_from_db()
    assert session.version == 3

    # mark_all with stale expected_version=2 fails
    with pytest.raises(StaleSaveError):
        mark_all(session, AttendanceStatus.PRESENT, ct_user, expected_version=2)

    # mark_all with expected_version=3 succeeds and increments to 4
    mark_all(session, AttendanceStatus.PRESENT, ct_user, expected_version=3)
    session.refresh_from_db()
    assert session.version == 4

    # submit_session with stale expected_version=3 fails
    with pytest.raises(StaleSaveError):
        submit_session(session, ct_user, expected_version=3)

    # submit_session with expected_version=4 succeeds and increments to 5
    sub_session, msg = submit_session(session, ct_user, expected_version=4)
    session.refresh_from_db()
    assert session.version == 5
    assert session.status == SessionStatus.SUBMITTED


def test_tap_several_students_then_submit_via_htmx(session_setup, client, monkeypatch):
    """Test: tap several students then submit as the same user succeeds without 409.
    
    Verifies that each per-tap response returns the updated version via OOB swap,
    which is included in subsequent taps and the final submission.
    """
    section = session_setup['section']
    ct_user = session_setup['ct_user']
    s1 = session_setup['s1']
    s2 = session_setup['s2']
    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.views.get_today', lambda: today)

    client.force_login(ct_user)
    date_str = '2026-10-15'
    mark_url = reverse('attendance:mark_student', kwargs={'section_id': section.id, 'date_str': date_str})
    submit_url = reverse('attendance:submit', kwargs={'section_id': section.id, 'date_str': date_str})

    # 1. Tap s1 with initial version=1 (session is created on first tap)
    resp1 = client.post(mark_url, {'student_id': str(s1.id), 'status': AttendanceStatus.PRESENT, 'version': '1'})
    assert resp1.status_code == 200
    # Response contains OOB input updating version to 2
    assert 'hx-swap-oob="true"' in resp1.content.decode()
    assert 'id="session-version-input"' in resp1.content.decode()
    assert 'value="2"' in resp1.content.decode()

    # 2. Tap s2 with version=2
    resp2 = client.post(mark_url, {'student_id': str(s2.id), 'status': AttendanceStatus.LATE, 'version': '2'})
    assert resp2.status_code == 200
    # Response contains OOB input updating version to 3
    assert 'value="3"' in resp2.content.decode()

    # 3. Submit register with version=3
    resp3 = client.post(submit_url, {'version': '3'})
    # Submitting succeeds without 409 and redirects
    assert resp3.status_code == 302

    session = AttendanceSession.objects.get(section=section, date=today)
    assert session.status == SessionStatus.SUBMITTED
    assert session.version == 4
    assert session.present_count == 1
    assert session.late_count == 1


def test_stale_save_htmx_returns_409(session_setup, client, monkeypatch):
    """Test that submitting an outdated version returns HTTP 409 Conflict."""
    section = session_setup['section']
    ct_user = session_setup['ct_user']
    s1 = session_setup['s1']
    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.views.get_today', lambda: today)

    client.force_login(ct_user)
    date_str = '2026-10-15'
    mark_url = reverse('attendance:mark_student', kwargs={'section_id': section.id, 'date_str': date_str})
    mark_all_url = reverse('attendance:mark_all', kwargs={'section_id': section.id, 'date_str': date_str})
    submit_url = reverse('attendance:submit', kwargs={'section_id': section.id, 'date_str': date_str})

    # Open session and bump version to 3
    session = open_session(section, today, ct_user)
    session.version = 3
    session.save(update_fields=['version'])

    # Stale per-tap with version=1 returns 409
    resp_tap = client.post(mark_url, {'student_id': str(s1.id), 'status': AttendanceStatus.PRESENT, 'version': '1'})
    assert resp_tap.status_code == 409
    assert "Expected version 1, found 3" in resp_tap.content.decode()

    # Stale mark-all with version=1 returns 409
    resp_all = client.post(mark_all_url, {'status': AttendanceStatus.PRESENT, 'version': '1'})
    assert resp_all.status_code == 409
    assert "Expected version 1, found 3" in resp_all.content.decode()

    # Stale submit with version=1 returns 409
    resp_sub = client.post(submit_url, {'version': '1'})
    assert resp_sub.status_code == 409
    assert "Expected version 1, found 3" in resp_sub.content.decode()



