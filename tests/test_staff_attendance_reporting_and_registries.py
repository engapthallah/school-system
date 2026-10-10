import datetime
import pytest
from django.core.exceptions import ValidationError, PermissionDenied
from django.utils import timezone

from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.academics.models import Shift
from apps.academics.services import can_archive_entity
from apps.attendance.models import (
    StaffAttendanceSession,
    StaffAttendanceRecord,
    StaffAttendanceStatus,
    SchoolClosure,
    SessionStatus,
)
from apps.attendance.staff_services import (
    open_staff_session,
    mark_staff,
    submit_staff_session,
)
from apps.attendance.staff_selectors import (
    staff_day_view,
    staff_school_day_dashboard,
    staff_range_report,
    staff_member_attendance,
    staff_concerns,
    my_attendance,
    compute_minutes_late,
)
from apps.staff.models import StaffMember, Position, StaffCategory, StaffStatus
from apps.staff.services import (
    archive_staff_member,
    get_registered_staff_profile_tabs,
)
from apps.timetable.models import TeachingDay


@pytest.fixture
def base_setup(db):
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    ht_role, _ = Role.objects.get_or_create(code=RoleCode.HEAD_TEACHER, defaults={'name': 'Head Teacher'})
    teacher_role, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})

    admin_user = User.objects.create_user(
        phone_number='+252615000001',
        password='Password123!',
        first_name='Admin',
        last_name='Rep'
    )
    admin_user.roles.add(admin_role)

    ht_user = User.objects.create_user(
        phone_number='+252615000002',
        password='Password123!',
        first_name='Head',
        last_name='Rep'
    )
    ht_user.roles.add(ht_role)

    shift_morning = Shift.objects.create(
        name='Morning Shift Report',
        code='MORN_REP',
        start_time='07:30',
        end_time='12:30',
        is_active=True
    )
    shift_afternoon = Shift.objects.create(
        name='Afternoon Shift Report',
        code='AFT_REP',
        start_time=None,  # No start time to test compute_minutes_late
        end_time=None,
        is_active=True
    )

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    cat_admin, _ = StaffCategory.objects.get_or_create(code='ADMINISTRATIVE', defaults={'name': 'Administrative'})
    pos_teach = Position.objects.create(title='Math Teacher Rep', category=cat_teach)
    pos_admin = Position.objects.create(title='Clerk Rep', category=cat_admin)

    # Teaching days: Mon (0) through Thu (3)
    for day in range(7):
        TeachingDay.objects.update_or_create(
            weekday=day,
            defaults={'is_teaching': (day in [0, 1, 2, 3])}
        )

    # 3 staff members
    staff1 = StaffMember.objects.create(
        staff_number='STF-REP-01',
        first_name='Ali',
        last_name='Farah',
        phone_number='+252615999001',
        hire_date=datetime.date(2026, 1, 1),
        position=pos_teach,
        status=StaffStatus.ACTIVE
    )
    staff1.shifts.add(shift_morning)

    staff2 = StaffMember.objects.create(
        staff_number='STF-REP-02',
        first_name='Amina',
        last_name='Warsame',
        phone_number='+252615999002',
        hire_date=datetime.date(2026, 1, 1),
        position=pos_admin,
        status=StaffStatus.ACTIVE
    )
    staff2.shifts.add(shift_morning)

    staff3 = StaffMember.objects.create(
        staff_number='STF-REP-03',
        first_name='Khadar',
        last_name='Hassan',
        phone_number='+252615999003',
        hire_date=datetime.date(2026, 1, 1),
        position=pos_teach,
        status=StaffStatus.ACTIVE
    )
    staff3.shifts.add(shift_afternoon)

    user1 = User.objects.create_user(
        phone_number='+252615000003',
        password='Password123!',
        first_name='Ali',
        last_name='Staff'
    )
    user1.roles.add(teacher_role)
    staff1.user = user1
    staff1.save()

    return {
        'admin_user': admin_user,
        'ht_user': ht_user,
        'user1': user1,
        'staff1': staff1,
        'staff2': staff2,
        'staff3': staff3,
        'shift_morning': shift_morning,
        'shift_afternoon': shift_afternoon,
    }


def test_compute_minutes_late():
    # Shift start 7:30
    shift_start = datetime.time(7, 30)
    # Check in 7:25 -> 0
    assert compute_minutes_late(datetime.time(7, 25), shift_start) == 0
    # Check in 7:30 -> 0
    assert compute_minutes_late(datetime.time(7, 30), shift_start) == 0
    # Check in 7:45 -> 15
    assert compute_minutes_late(datetime.time(7, 45), shift_start) == 15
    # Check in 8:30 -> 60
    assert compute_minutes_late(datetime.time(8, 30), shift_start) == 60
    # No start time -> None
    assert compute_minutes_late(datetime.time(8, 30), None) is None
    # No check in time -> None
    assert compute_minutes_late(None, shift_start) is None


def test_staff_day_view_and_note_privacy(base_setup):
    admin = base_setup['admin_user']
    ht = base_setup['ht_user']
    user1 = base_setup['user1']
    staff1 = base_setup['staff1']
    staff2 = base_setup['staff2']
    shift = base_setup['shift_morning']

    target_date = datetime.date(2026, 3, 2)  # Monday
    session = open_staff_session(target_date, shift, actor=admin)

    # Mark staff1 Late with check-in time and sensitive note
    mark_staff(session, staff1, StaffAttendanceStatus.LATE, check_in_time=datetime.time(7, 45), note="Confidential medical appointment", actor=admin)
    # Mark staff2 Excused with note
    mark_staff(session, staff2, StaffAttendanceStatus.EXCUSED, note="Bereavement in family", actor=admin)

    # 1. Admin views day view -> can see all notes
    admin_view = staff_day_view(session, requesting_user=admin)
    rec1 = next(r for r in admin_view['records'] if r['staff_id'] == staff1.id)
    assert rec1['note'] == "Confidential medical appointment"
    assert rec1['minutes_late'] == 15

    # 2. Head Teacher views day view -> can see all notes
    ht_view = staff_day_view(session, requesting_user=ht)
    rec2 = next(r for r in ht_view['records'] if r['staff_id'] == staff2.id)
    assert rec2['note'] == "Bereavement in family"

    # 3. Staff 1 views day view -> can see own note, but NOT staff 2's note
    staff1_view = staff_day_view(session, requesting_user=user1)
    s1_rec = next(r for r in staff1_view['records'] if r['staff_id'] == staff1.id)
    s2_rec = next(r for r in staff1_view['records'] if r['staff_id'] == staff2.id)
    assert s1_rec['note'] == "Confidential medical appointment"
    assert s2_rec['note'] == ""  # Masked for others


def test_staff_school_day_dashboard(base_setup):
    admin = base_setup['admin_user']
    staff1 = base_setup['staff1']
    staff2 = base_setup['staff2']
    shift_m = base_setup['shift_morning']
    shift_a = base_setup['shift_afternoon']

    monday = datetime.date(2026, 3, 2)
    session = open_staff_session(monday, shift_m, actor=admin)
    mark_staff(session, staff1, StaffAttendanceStatus.PRESENT, actor=admin)
    mark_staff(session, staff2, StaffAttendanceStatus.ABSENT, actor=admin)
    submit_staff_session(session, actor=admin)

    # Dashboard for monday
    dash = staff_school_day_dashboard(monday)
    assert dash['is_teaching_day'] is True

    card_m = next(c for c in dash['shift_cards'] if c['shift'].id == shift_m.id)
    assert card_m['state'] == 'SUBMITTED'
    assert card_m['counts']['present'] == 1
    assert card_m['counts']['absent'] == 1
    assert card_m['rate'] == 50.0  # 1 / (1 + 1) * 100

    card_a = next(c for c in dash['shift_cards'] if c['shift'].id == shift_a.id)
    assert card_a['state'] == 'NOT_STARTED'

    # Absent list includes staff2
    assert any(a['staff_id'] == staff2.id for a in dash['absent_list'])

    # Friday (4) is not a teaching day
    friday = datetime.date(2026, 3, 6)
    dash_fri = staff_school_day_dashboard(friday)
    assert dash_fri['is_teaching_day'] is False
    card_fri = next(c for c in dash_fri['shift_cards'] if c['shift'].id == shift_m.id)
    assert card_fri['state'] == 'NOT_WORKING_DAY'


def test_staff_range_report_and_rate(base_setup):
    admin = base_setup['admin_user']
    staff1 = base_setup['staff1']
    staff2 = base_setup['staff2']
    shift_m = base_setup['shift_morning']

    # Day 1 (Monday): staff1 PRESENT, staff2 LATE (7:40, 10 mins)
    d1 = datetime.date(2026, 3, 2)
    s1 = open_staff_session(d1, shift_m, actor=admin)
    mark_staff(s1, staff1, StaffAttendanceStatus.PRESENT, actor=admin)
    mark_staff(s1, staff2, StaffAttendanceStatus.LATE, check_in_time=datetime.time(7, 40), actor=admin)
    submit_staff_session(s1, actor=admin)

    # Day 2 (Tuesday): staff1 ABSENT, staff2 EXCUSED
    d2 = datetime.date(2026, 3, 3)
    s2 = open_staff_session(d2, shift_m, actor=admin)
    mark_staff(s2, staff1, StaffAttendanceStatus.ABSENT, actor=admin)
    mark_staff(s2, staff2, StaffAttendanceStatus.EXCUSED, note="Doctor appointment", actor=admin)
    submit_staff_session(s2, actor=admin)

    # Day 3 (Wednesday): staff1 ON_LEAVE, staff2 PRESENT
    d3 = datetime.date(2026, 3, 4)
    s3 = open_staff_session(d3, shift_m, actor=admin)
    mark_staff(s3, staff1, StaffAttendanceStatus.ON_LEAVE, actor=admin)
    mark_staff(s3, staff2, StaffAttendanceStatus.PRESENT, actor=admin)
    submit_staff_session(s3, actor=admin)

    report = staff_range_report(start=d1, end=d3)
    # Check staff1: 1 PRESENT, 0 LATE, 1 ABSENT, 0 EXCUSED, 1 ON_LEAVE
    # Rate: (1 + 0) / (1 + 0 + 1 + 0) = 50.0% (ON_LEAVE excluded!)
    r_staff1 = next(r for r in report if r['staff_id'] == staff1.id)
    assert r_staff1['present_count'] == 1
    assert r_staff1['absent_count'] == 1
    assert r_staff1['on_leave_count'] == 1
    assert r_staff1['countable_count'] == 2
    assert r_staff1['rate'] == 50.0

    # Check staff2: 1 PRESENT, 1 LATE, 0 ABSENT, 1 EXCUSED, 0 ON_LEAVE
    # Rate: (1 + 1) / (1 + 1 + 0 + 1) = 2/3 = 66.7%
    r_staff2 = next(r for r in report if r['staff_id'] == staff2.id)
    assert r_staff2['present_count'] == 1
    assert r_staff2['late_count'] == 1
    assert r_staff2['excused_count'] == 1
    assert r_staff2['rate'] == 66.7
    assert r_staff2['total_late_minutes'] == 10


def test_staff_member_attendance_and_my_attendance(base_setup):
    admin = base_setup['admin_user']
    user1 = base_setup['user1']
    staff1 = base_setup['staff1']
    staff2 = base_setup['staff2']
    shift = base_setup['shift_morning']

    d1 = datetime.date(2026, 3, 2)
    s1 = open_staff_session(d1, shift, actor=admin)
    mark_staff(s1, staff1, StaffAttendanceStatus.PRESENT, actor=admin)
    mark_staff(s1, staff2, StaffAttendanceStatus.PRESENT, actor=admin)
    submit_staff_session(s1, actor=admin)

    # 1. Staff 1 reads my_attendance -> sees own data
    my_att = my_attendance(user1)
    assert my_att['has_staff_record'] is True
    assert my_att['staff'].id == staff1.id
    assert my_att['summary']['present_count'] == 1
    assert len(my_att['records']) == 1

    # 2. User without staff record -> gets empty state
    no_staff_user = User.objects.create_user(
        phone_number='+252615000004',
        password='Password123!',
        first_name='No',
        last_name='Staff'
    )
    empty_att = my_attendance(no_staff_user)
    assert empty_att['has_staff_record'] is False
    assert empty_att['staff'] is None
    assert empty_att['records'] == []


def test_staff_concerns(base_setup):
    admin = base_setup['admin_user']
    staff1 = base_setup['staff1']
    staff2 = base_setup['staff2']
    shift = base_setup['shift_morning']

    # Create 3 consecutive teaching days where staff1 is ABSENT or EXCUSED
    # Mon Mar 2, Tue Mar 3, Wed Mar 4
    dates = [datetime.date(2026, 3, 2), datetime.date(2026, 3, 3), datetime.date(2026, 3, 4)]
    for d in dates:
        sess = open_staff_session(d, shift, actor=admin)
        mark_staff(sess, staff1, StaffAttendanceStatus.ABSENT, actor=admin)
        mark_staff(sess, staff2, StaffAttendanceStatus.PRESENT, actor=admin)
        submit_staff_session(sess, actor=admin)

    concerns = staff_concerns(start=dates[0], end=dates[-1])
    # staff1 should trigger consecutive absences alert (threshold = 3)
    consec_staff_ids = [c['staff_id'] for c in concerns['consecutive_absences']]
    assert staff1.id in consec_staff_ids

    # staff1 rate is 0/3 = 0% < 90% -> low rate alert
    low_rate_ids = [c['staff_id'] for c in concerns['low_rate']]
    assert staff1.id in low_rate_ids


def test_staff_profile_tab_registry(base_setup):
    admin = base_setup['admin_user']
    ht = base_setup['ht_user']
    user1 = base_setup['user1']
    staff1 = base_setup['staff1']
    staff2 = base_setup['staff2']

    # Admin viewing staff1 profile -> tab permitted
    tabs_admin = get_registered_staff_profile_tabs(admin, staff1)
    assert any(t['code'] == 'attendance' for t in tabs_admin)

    # Head Teacher viewing staff1 profile -> tab permitted
    tabs_ht = get_registered_staff_profile_tabs(ht, staff1)
    assert any(t['code'] == 'attendance' for t in tabs_ht)

    # staff1 (user1) viewing own profile -> tab permitted
    tabs_self = get_registered_staff_profile_tabs(user1, staff1)
    assert any(t['code'] == 'attendance' for t in tabs_self)

    # staff1 (user1) viewing staff2 profile -> tab NOT permitted
    tabs_other = get_registered_staff_profile_tabs(user1, staff2)
    assert not any(t['code'] == 'attendance' for t in tabs_other)


def test_archive_staff_member_blocked_by_attendance(base_setup):
    admin = base_setup['admin_user']
    staff2 = base_setup['staff2']
    shift = base_setup['shift_morning']

    target_date = datetime.date(2026, 3, 2)
    sess = open_staff_session(target_date, shift, actor=admin)
    # staff2 has an attendance record now

    # Attempt to archive staff2
    with pytest.raises(ValidationError) as exc:
        archive_staff_member(staff2, actor=admin, reason="Test archive")
    assert "attendance record(s) exist" in str(exc.value)


def test_shift_archive_blocked_by_staff_attendance(base_setup):
    admin = base_setup['admin_user']
    shift = base_setup['shift_morning']

    target_date = datetime.date(2026, 3, 2)
    sess = open_staff_session(target_date, shift, actor=admin)

    can_arch, reason = can_archive_entity('shift', shift)
    assert can_arch is False
    assert "staff attendance session(s)" in reason
