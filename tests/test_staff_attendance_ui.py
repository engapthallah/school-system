import datetime
import pytest
from django.urls import reverse
from django.test import Client

from apps.accounts.models import User, Role, AuthEvent
from apps.accounts.permissions import RoleCode
from apps.core.models import AuditEvent
from apps.academics.models import Shift
from apps.attendance.models import (
    StaffAttendanceSession,
    StaffAttendanceRecord,
    StaffAttendanceStatus,
    SessionStatus,
)
from apps.staff.models import StaffMember, Position, StaffCategory, StaffStatus
from apps.timetable.models import TeachingDay


@pytest.fixture
def ui_setup(db):
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    ht_role, _ = Role.objects.get_or_create(code=RoleCode.HEAD_TEACHER, defaults={'name': 'Head Teacher'})
    teacher_role, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})
    accountant_role, _ = Role.objects.get_or_create(code=RoleCode.ACCOUNTANT, defaults={'name': 'Accountant'})

    # Admin user
    admin_user = User.objects.create_user(
        phone_number='+252615111111',
        password='Password123!',
        first_name='Admin',
        last_name='User'
    )
    admin_user.roles.add(admin_role)

    # Head Teacher user
    ht_user = User.objects.create_user(
        phone_number='+252615111112',
        password='Password123!',
        first_name='Head',
        last_name='Teacher'
    )
    ht_user.roles.add(ht_role)

    # Teacher user
    teacher_user = User.objects.create_user(
        phone_number='+252615111113',
        password='Password123!',
        first_name='Teacher',
        last_name='User'
    )
    teacher_user.roles.add(teacher_role)

    # Accountant user (no staff attendance permission)
    accountant_user = User.objects.create_user(
        phone_number='+252615111114',
        password='Password123!',
        first_name='Accountant',
        last_name='User'
    )
    accountant_user.roles.add(accountant_role)

    shift = Shift.objects.create(
        name='Morning Shift UI',
        code='MORN_UI',
        start_time='07:30',
        end_time='12:30',
        is_active=True
    )

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title='Teacher UI', category=cat_teach)

    for day in range(7):
        TeachingDay.objects.update_or_create(
            weekday=day,
            defaults={'is_teaching': (day in [0, 1, 2, 3])}
        )

    # Staff 1 linked to Admin
    staff_admin = StaffMember.objects.create(
        user=admin_user,
        staff_number='STF-UI-01',
        first_name='Admin',
        last_name='Staff',
        phone_number='+252615111111',
        hire_date=datetime.date(2026, 1, 1),
        position=pos,
        status=StaffStatus.ACTIVE
    )
    staff_admin.shifts.add(shift)

    # Staff 2 linked to Teacher
    staff_teacher = StaffMember.objects.create(
        user=teacher_user,
        staff_number='STF-UI-02',
        first_name='Teacher',
        last_name='Staff',
        phone_number='+252615111113',
        hire_date=datetime.date(2026, 1, 1),
        position=pos,
        status=StaffStatus.ACTIVE
    )
    staff_teacher.shifts.add(shift)

    return {
        'admin_user': admin_user,
        'ht_user': ht_user,
        'teacher_user': teacher_user,
        'accountant_user': accountant_user,
        'staff_admin': staff_admin,
        'staff_teacher': staff_teacher,
        'shift': shift,
    }


def test_staff_dashboard_permissions(ui_setup):
    client = Client()

    # 1. Unauthenticated -> 302 to login
    res = client.get(reverse('attendance:staff_dashboard'))
    assert res.status_code == 302
    assert '/accounts/login/' in res.url

    # 2. Accountant (no staff attendance permission) -> 403 Forbidden & AuthEvent
    client.force_login(ui_setup['accountant_user'])
    res = client.get(reverse('attendance:staff_dashboard'))
    assert res.status_code == 403
    assert AuthEvent.objects.filter(
        user=ui_setup['accountant_user'],
        event_type=AuthEvent.EVENT_PERMISSION_DENIED
    ).exists()

    # 3. Teacher -> 403 Forbidden & AuthEvent
    client.force_login(ui_setup['teacher_user'])
    res = client.get(reverse('attendance:staff_dashboard'))
    assert res.status_code == 403

    # 4. Admin -> 200 OK
    client.force_login(ui_setup['admin_user'])
    res = client.get(reverse('attendance:staff_dashboard'))
    assert res.status_code == 200
    assert 'Staff Daily Attendance' in res.content.decode()

    # 5. Head Teacher -> 200 OK
    client.force_login(ui_setup['ht_user'])
    res = client.get(reverse('attendance:staff_dashboard'))
    assert res.status_code == 200


def test_staff_take_attendance_view_and_self_marking_prohibition(ui_setup):
    client = Client()
    admin_user = ui_setup['admin_user']
    staff_admin = ui_setup['staff_admin']
    staff_teacher = ui_setup['staff_teacher']
    shift = ui_setup['shift']

    target_date = datetime.date(2026, 3, 2)  # Monday teaching day
    take_url = reverse('attendance:staff_take_attendance', kwargs={'date_str': target_date.isoformat(), 'shift_id': shift.id})

    # Admin opens take page
    client.force_login(admin_user)
    res = client.get(take_url)
    assert res.status_code == 200
    content = res.content.decode()

    # Admin's own row should state: "Marked by another authorised user"
    assert "Marked by another authorised user" in content

    # 1. Admin attempts to mark Teacher -> succeeds
    mark_teacher_url = reverse('attendance:staff_mark_htmx', kwargs={'date_str': target_date.isoformat(), 'shift_id': shift.id, 'staff_id': staff_teacher.id})
    res = client.post(mark_teacher_url, {'status': 'PRESENT', 'check_in_time': '07:30', 'note': ''})
    assert res.status_code == 200

    # 2. Admin attempts to mark THEIR OWN RECORD -> 400 Bad Request
    mark_self_url = reverse('attendance:staff_mark_htmx', kwargs={'date_str': target_date.isoformat(), 'shift_id': shift.id, 'staff_id': staff_admin.id})
    res = client.post(mark_self_url, {'status': 'PRESENT', 'check_in_time': '07:30', 'note': ''})
    assert res.status_code == 400
    assert "cannot mark your own" in res.json()['error'].lower()

    # 3. Head Teacher logs in and marks Admin's record -> succeeds
    client.force_login(ui_setup['ht_user'])
    res = client.post(mark_self_url, {'status': 'PRESENT', 'check_in_time': '07:30', 'note': ''})
    assert res.status_code == 200


def test_staff_submit_and_correction_flow(ui_setup):
    client = Client()
    admin_user = ui_setup['admin_user']
    ht_user = ui_setup['ht_user']
    staff_admin = ui_setup['staff_admin']
    staff_teacher = ui_setup['staff_teacher']
    shift = ui_setup['shift']

    target_date = datetime.date(2026, 3, 2)
    take_url = reverse('attendance:staff_take_attendance', kwargs={'date_str': target_date.isoformat(), 'shift_id': shift.id})
    submit_url = reverse('attendance:staff_submit', kwargs={'date_str': target_date.isoformat(), 'shift_id': shift.id})

    # 1. Open register
    client.force_login(admin_user)
    client.get(take_url)

    # 2. Try to submit while unmarked -> refused
    res = client.post(submit_url, follow=True)
    assert "still unmarked" in res.content.decode()

    # 3. Mark both records
    client.force_login(ht_user)
    mark_admin_url = reverse('attendance:staff_mark_htmx', kwargs={'date_str': target_date.isoformat(), 'shift_id': shift.id, 'staff_id': staff_admin.id})
    client.post(mark_admin_url, {'status': 'PRESENT', 'check_in_time': '07:30'})

    client.force_login(admin_user)
    mark_teacher_url = reverse('attendance:staff_mark_htmx', kwargs={'date_str': target_date.isoformat(), 'shift_id': shift.id, 'staff_id': staff_teacher.id})
    client.post(mark_teacher_url, {'status': 'LATE', 'check_in_time': '07:45'})

    # 4. Submit register
    res = client.post(submit_url, follow=True)
    assert res.status_code == 200
    assert "successfully submitted and locked" in res.content.decode()

    # 5. Correct teacher's record with reason
    rec_teacher = StaffAttendanceRecord.objects.get(staff=staff_teacher, session__date=target_date)
    correct_url = reverse('attendance:staff_correct_record', kwargs={'record_id': rec_teacher.id})

    res = client.post(correct_url, {
        'status': 'EXCUSED',
        'note': 'Approved official delay',
        'reason': 'Teacher submitted official permission slip late'
    }, follow=True)
    assert res.status_code == 200
    assert "corrected successfully" in res.content.decode()

    rec_teacher.refresh_from_db()
    assert rec_teacher.status == StaffAttendanceStatus.EXCUSED
    assert rec_teacher.note == 'Approved official delay'


def test_csv_exports_security_and_audit(ui_setup):
    client = Client()
    admin_user = ui_setup['admin_user']
    accountant_user = ui_setup['accountant_user']

    # 1. Accountant denied CSV export -> 403
    client.force_login(accountant_user)
    res = client.get(reverse('attendance:staff_range_report_csv'))
    assert res.status_code == 403

    res = client.get(reverse('attendance:staff_concerns_csv'))
    assert res.status_code == 403

    # 2. Admin export Range Report CSV -> 200 text/csv
    client.force_login(admin_user)
    res = client.get(reverse('attendance:staff_range_report_csv'))
    assert res.status_code == 200
    assert res['Content-Type'] == 'text/csv; charset=utf-8'
    assert 'Staff Number' in res.content.decode()

    # Audit row recorded
    assert AuditEvent.objects.filter(
        actor=admin_user,
        event_type='STAFF_ATTENDANCE_REPORT_EXPORTED'
    ).exists()

    # 3. Admin export Concerns CSV -> 200 text/csv
    res = client.get(reverse('attendance:staff_concerns_csv'))
    assert res.status_code == 200
    assert res['Content-Type'] == 'text/csv; charset=utf-8'
    assert 'CONSECUTIVE ABSENCES ALERT' in res.content.decode()

    assert AuditEvent.objects.filter(
        actor=admin_user,
        event_type='STAFF_ATTENDANCE_CONCERNS_EXPORTED'
    ).exists()


def test_my_attendance_views(ui_setup):
    client = Client()
    teacher_user = ui_setup['teacher_user']
    accountant_user = ui_setup['accountant_user']

    # 1. Unauthenticated -> redirect to login
    res = client.get(reverse('attendance:my_attendance'))
    assert res.status_code == 302
    assert '/accounts/login/' in res.url

    # 2. User with linked StaffMember (teacher) -> 200 OK showing own attendance
    client.force_login(teacher_user)
    res = client.get(reverse('attendance:my_attendance'))
    assert res.status_code == 200
    assert 'My Attendance' in res.content.decode()
    assert ui_setup['staff_teacher'].staff_number in res.content.decode()

    # 3. User with NO linked StaffMember (accountant) -> 200 OK showing empty state (not 403!)
    client.force_login(accountant_user)
    res = client.get(reverse('attendance:my_attendance'))
    assert res.status_code == 200
    assert 'No Linked Staff Record Found' in res.content.decode()


def test_special_working_day_flow(ui_setup):
    client = Client()
    admin_user = ui_setup['admin_user']
    shift = ui_setup['shift']

    friday_date = datetime.date(2026, 3, 6)  # Friday is not a teaching day

    client.force_login(admin_user)
    special_url = reverse('attendance:staff_open_special_day')

    # 1. Reason blank -> rejected
    res = client.post(special_url, {
        'date': friday_date.isoformat(),
        'shift_id': str(shift.id),
        'reason': ''
    }, follow=True)
    assert "A reason is mandatory" in res.content.decode()

    # 2. Reason provided -> register opens with is_special_day=True
    res = client.post(special_url, {
        'date': friday_date.isoformat(),
        'shift_id': str(shift.id),
        'reason': 'Curriculum Planning Day'
    }, follow=True)
    assert res.status_code == 200

    sess = StaffAttendanceSession.objects.get(date=friday_date, shift=shift)
    assert sess.is_special_day is True
    assert sess.special_day_reason == 'Curriculum Planning Day'
