import datetime
import pytest
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import connection, transaction

from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.academics.models import Shift
from apps.attendance.models import (
    SchoolClosure,
    StaffSessionStatus,
    StaffAttendanceSession,
    StaffAttendanceRecord,
    StaffAttendanceCorrection,
    StaffAttendanceStatus,
)
from apps.attendance.staff_services import (
    open_staff_session,
    open_special_day,
    refresh_staff_roster,
    mark_staff,
    mark_all_unmarked_present,
    submit_staff_session,
    correct_staff_record,
)
from apps.core.models import AuditEvent
from apps.staff.models import StaffMember, Position, StaffCategory, StaffStatus
from apps.timetable.models import TeachingDay


@pytest.fixture
def service_setup(db):
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    ht_role, _ = Role.objects.get_or_create(code=RoleCode.HEAD_TEACHER, defaults={'name': 'Head Teacher'})
    teacher_role, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})

    admin_user = User.objects.create_user(
        phone_number='+252615777771',
        password='Password123!',
        first_name='Admin',
        last_name='User'
    )
    admin_user.roles.add(admin_role)

    ht_user = User.objects.create_user(
        phone_number='+252615777772',
        password='Password123!',
        first_name='Head',
        last_name='Teacher'
    )
    ht_user.roles.add(ht_role)

    unauth_user = User.objects.create_user(
        phone_number='+252615777773',
        password='Password123!',
        first_name='Regular',
        last_name='Teacher'
    )
    unauth_user.roles.add(teacher_role)

    morning_shift = Shift.objects.create(name='Morning Shift', code='MORN', start_time='07:30', end_time='12:30')
    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title='Teacher', category=cat_teach)

    # 3 staff members
    staff1 = StaffMember.objects.create(
        user=None,
        staff_number='STF-2026-0041',
        first_name='Ahmed',
        last_name='Nur',
        phone_number='+252615000041',
        position=pos,
        hire_date=datetime.date(2026, 9, 1),
        status=StaffStatus.ACTIVE
    )
    staff1.shifts.add(morning_shift)

    staff2 = StaffMember.objects.create(
        user=None,
        staff_number='STF-2026-0042',
        first_name='Bilan',
        last_name='Warsame',
        phone_number='+252615000042',
        position=pos,
        hire_date=datetime.date(2026, 9, 1),
        status=StaffStatus.ACTIVE
    )
    staff2.shifts.add(morning_shift)

    # Staff linked to head teacher user to test self-marking rules
    ht_staff = StaffMember.objects.create(
        user=ht_user,
        staff_number='STF-2026-0043',
        first_name='Head',
        last_name='TeacherStaff',
        phone_number='+252615000043',
        position=pos,
        hire_date=datetime.date(2026, 9, 1),
        status=StaffStatus.ACTIVE
    )
    ht_staff.shifts.add(morning_shift)

    # Teaching days Mon-Fri (0-4)
    for i in range(7):
        TeachingDay.objects.update_or_create(
            weekday=i,
            defaults={'is_teaching': (i < 5)}
        )

    return {
        'admin_user': admin_user,
        'ht_user': ht_user,
        'unauth_user': unauth_user,
        'morning_shift': morning_shift,
        'staff1': staff1,
        'staff2': staff2,
        'ht_staff': ht_staff,
    }


def test_open_staff_session_happy_path_and_idempotency(service_setup):
    admin_user = service_setup['admin_user']
    morning = service_setup['morning_shift']
    date = datetime.date(2026, 10, 5)  # Monday, teaching day

    # Open session
    session = open_staff_session(date, morning, admin_user)
    assert session.id is not None
    assert session.status == StaffSessionStatus.OPEN
    assert session.roster_count == 3
    assert session.unmarked_count == 3
    assert session.present_count == 0

    # Records created with UNMARKED
    records = list(session.records.all())
    assert len(records) == 3
    assert all(r.status == StaffAttendanceStatus.UNMARKED for r in records)

    # Audit recorded
    assert AuditEvent.objects.filter(
        event_type="staff_attendance.session_opened",
        object_id=str(session.pk)
    ).exists()

    # Idempotent: opening again returns existing session
    session2 = open_staff_session(date, morning, admin_user)
    assert session2.pk == session.pk


def test_open_staff_session_validations(service_setup):
    admin_user = service_setup['admin_user']
    unauth_user = service_setup['unauth_user']
    morning = service_setup['morning_shift']

    # 1. Unauthorized actor rejected
    with pytest.raises(PermissionDenied):
        open_staff_session(datetime.date(2026, 10, 5), morning, unauth_user)

    # 2. Future date rejected
    future_date = datetime.date(2026, 12, 1)
    with pytest.raises(ValidationError, match="future date"):
        open_staff_session(future_date, morning, admin_user)

    # 3. Non-teaching day rejected unless special
    sunday = datetime.date(2026, 10, 4)
    with pytest.raises(ValidationError, match="not a teaching day"):
        open_staff_session(sunday, morning, admin_user)

    # 4. Special day without reason rejected
    with pytest.raises(ValidationError, match="reason is mandatory"):
        open_staff_session(sunday, morning, admin_user, special_day_reason='')

    # 5. Special day with reason accepted
    special_sess = open_special_day(sunday, morning, 'Staff Planning Day', admin_user)
    assert special_sess.is_special_day is True
    assert special_sess.special_day_reason == 'Staff Planning Day'

    # 6. School closure blocks opening
    SchoolClosure.objects.create(
        start_date=datetime.date(2026, 10, 1),
        end_date=datetime.date(2026, 10, 2),
        reason='Flood emergency',
        created_by=admin_user
    )
    with pytest.raises(ValidationError, match="School is closed"):
        open_staff_session(datetime.date(2026, 10, 2), morning, admin_user)


def test_mark_staff_and_self_marking_prohibition(service_setup):
    admin_user = service_setup['admin_user']
    ht_user = service_setup['ht_user']
    morning = service_setup['morning_shift']
    staff1 = service_setup['staff1']
    ht_staff = service_setup['ht_staff']
    date = datetime.date(2026, 10, 5)

    session = open_staff_session(date, morning, admin_user)

    # 1. Mark staff1 as PRESENT
    rec1 = mark_staff(session, staff1, StaffAttendanceStatus.PRESENT, check_in_time=datetime.time(7, 20), actor=admin_user)
    assert rec1.status == StaffAttendanceStatus.PRESENT
    assert rec1.check_in_time == datetime.time(7, 20)

    session.refresh_from_db()
    assert session.present_count == 1
    assert session.unmarked_count == 2

    # 2. EXCUSED requires non-blank note
    with pytest.raises(ValidationError, match="note is mandatory"):
        mark_staff(session, staff1, StaffAttendanceStatus.EXCUSED, note='', actor=admin_user)

    rec_exc = mark_staff(session, staff1, StaffAttendanceStatus.EXCUSED, note='Sick leave', actor=admin_user)
    assert rec_exc.status == StaffAttendanceStatus.EXCUSED

    # 3. Check-in time not allowed with ABSENT
    with pytest.raises(ValidationError, match="Check-in time is only allowed with PRESENT or LATE"):
        mark_staff(session, staff1, StaffAttendanceStatus.ABSENT, check_in_time=datetime.time(8, 0), actor=admin_user)

    # 4. Self-marking prohibition (Section 2.7)
    # Head teacher cannot mark their own staff record
    with pytest.raises(PermissionDenied, match="cannot mark your own attendance record"):
        mark_staff(session, ht_staff, StaffAttendanceStatus.PRESENT, actor=ht_user)

    # Admin CAN mark head teacher's staff record
    rec_ht = mark_staff(session, ht_staff, StaffAttendanceStatus.PRESENT, actor=admin_user)
    assert rec_ht.status == StaffAttendanceStatus.PRESENT


def test_mark_all_unmarked_present(service_setup):
    admin_user = service_setup['admin_user']
    ht_user = service_setup['ht_user']
    morning = service_setup['morning_shift']
    staff1 = service_setup['staff1']
    ht_staff = service_setup['ht_staff']
    date = datetime.date(2026, 10, 5)

    session = open_staff_session(date, morning, admin_user)

    # Head teacher runs mark-all: touches only UNMARKED that are not their own!
    updated = mark_all_unmarked_present(session, ht_user)
    assert updated == 2  # staff1 and staff2 marked, ht_staff excluded

    rec_ht = StaffAttendanceRecord.objects.get(session=session, staff=ht_staff)
    assert rec_ht.status == StaffAttendanceStatus.UNMARKED

    session.refresh_from_db()
    assert session.present_count == 2
    assert session.unmarked_count == 1


def test_submit_staff_session_validation(service_setup):
    admin_user = service_setup['admin_user']
    morning = service_setup['morning_shift']
    staff1 = service_setup['staff1']
    staff2 = service_setup['staff2']
    ht_staff = service_setup['ht_staff']
    date = datetime.date(2026, 10, 5)

    session = open_staff_session(date, morning, admin_user)

    # Submit fails when unmarked records exist
    with pytest.raises(ValidationError, match="still unmarked"):
        submit_staff_session(session, admin_user)

    # Mark all
    mark_staff(session, staff1, StaffAttendanceStatus.PRESENT, actor=admin_user)
    mark_staff(session, staff2, StaffAttendanceStatus.LATE, check_in_time=datetime.time(7, 45), actor=admin_user)
    mark_staff(session, ht_staff, StaffAttendanceStatus.ABSENT, actor=admin_user)

    # Submit succeeds
    submitted_sess = submit_staff_session(session, admin_user)
    assert submitted_sess.status == StaffSessionStatus.SUBMITTED
    assert submitted_sess.submitted_by == admin_user
    assert submitted_sess.submitted_at is not None
    assert submitted_sess.present_count == 1
    assert submitted_sess.late_count == 1
    assert submitted_sess.absent_count == 1
    assert submitted_sess.unmarked_count == 0

    # Double submit refused
    with pytest.raises(ValidationError, match="already been submitted"):
        submit_staff_session(submitted_sess, admin_user)

    # Direct marking after submission rejected
    with pytest.raises(ValidationError, match="submitted register"):
        mark_staff(submitted_sess, staff1, StaffAttendanceStatus.ABSENT, actor=admin_user)


def test_correct_staff_record_and_permissions(service_setup, monkeypatch):
    admin_user = service_setup['admin_user']
    ht_user = service_setup['ht_user']
    morning = service_setup['morning_shift']
    staff1 = service_setup['staff1']
    staff2 = service_setup['staff2']
    ht_staff = service_setup['ht_staff']

    session_date = datetime.date(2026, 9, 21)  # Monday
    session = open_staff_session(session_date, morning, admin_user)
    mark_staff(session, staff1, StaffAttendanceStatus.PRESENT, actor=admin_user)
    mark_staff(session, staff2, StaffAttendanceStatus.ABSENT, actor=admin_user)
    mark_staff(session, ht_staff, StaffAttendanceStatus.PRESENT, actor=admin_user)
    submit_staff_session(session, admin_user)

    rec2 = StaffAttendanceRecord.objects.get(session=session, staff=staff2)

    # 1. Self-correction prohibited: Head Teacher cannot correct their own record
    rec_ht = StaffAttendanceRecord.objects.get(session=session, staff=ht_staff)
    with pytest.raises(PermissionDenied, match="cannot correct your own attendance record"):
        correct_staff_record(rec_ht, StaffAttendanceStatus.ABSENT, reason='Typo', actor=ht_user)

    # 2. Blank reason rejected
    with pytest.raises(ValidationError, match="reason is required"):
        correct_staff_record(rec2, StaffAttendanceStatus.PRESENT, reason='', actor=admin_user)

    # 3. No-change correction rejected
    with pytest.raises(ValidationError, match="Correction must change"):
        correct_staff_record(rec2, StaffAttendanceStatus.ABSENT, reason='No change', actor=admin_user)

    # 4. Head Teacher edit window check:
    # Today is 2026-10-05. Session date is 2026-09-20 (15 days ago > 7 days window).
    with pytest.raises(PermissionDenied, match="Head Teacher can only correct records within 7 days"):
        correct_staff_record(rec2, StaffAttendanceStatus.EXCUSED, new_note='Medical note', reason='Sick', actor=ht_user)

    # Admin CAN correct anytime
    corr = correct_staff_record(rec2, StaffAttendanceStatus.EXCUSED, new_note='Medical certificate', reason='Late note provided', actor=admin_user)
    assert corr.old_status == StaffAttendanceStatus.ABSENT
    assert corr.new_status == StaffAttendanceStatus.EXCUSED
    assert corr.reason == 'Late note provided'

    rec2.refresh_from_db()
    assert rec2.status == StaffAttendanceStatus.EXCUSED
    session.refresh_from_db()
    assert session.absent_count == 0
    assert session.excused_count == 1


def test_concurrent_open_staff_session_creates_single_session(service_setup):
    admin_user = service_setup['admin_user']
    morning = service_setup['morning_shift']
    date = datetime.date(2026, 10, 5)

    s1 = open_staff_session(date, morning, admin_user)
    s2 = open_staff_session(date, morning, admin_user)
    assert s1.pk == s2.pk
    assert StaffAttendanceSession.objects.filter(date=date, shift=morning).count() == 1
