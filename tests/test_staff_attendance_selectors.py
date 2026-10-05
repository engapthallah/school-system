import datetime
import zoneinfo
import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.accounts.models import User
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift
from apps.attendance.models import (
    SchoolClosure,
    SessionStatus,
    StaffAttendanceSession,
    StaffAttendanceStatus,
    AttendanceSession,
)
from apps.attendance.selectors import get_today
from apps.attendance.services import create_closure, update_closure
from apps.attendance.staff_selectors import (
    staff_status_on,
    expected_staff,
    staff_expected_dates,
    ExpectedStaffResult,
)
from apps.staff.models import StaffMember, Position, PositionCategory, StaffStatus, StaffStatusChange
from apps.timetable.models import TeachingDay

MOGADISHU_TZ = zoneinfo.ZoneInfo("Africa/Mogadishu")


@pytest.fixture
def selector_setup(db):
    user = User.objects.create_user(
        phone_number='+252615888888',
        password='Password123!',
        first_name='Admin',
        last_name='User'
    )
    morning_shift = Shift.objects.create(name='Morning Shift', code='MORN', start_time='07:30', end_time='12:30')
    afternoon_shift = Shift.objects.create(name='Afternoon Shift', code='AFTN', start_time='13:00', end_time='17:30')
    
    pos = Position.objects.create(title='Teacher', category=PositionCategory.TEACHING)

    # Standard teaching days Mon-Fri (0-4)
    for i in range(7):
        TeachingDay.objects.update_or_create(
            weekday=i,
            defaults={'is_teaching': (i < 5)}
        )

    return {
        'user': user,
        'morning_shift': morning_shift,
        'afternoon_shift': afternoon_shift,
        'pos': pos,
    }


def test_staff_status_on_reconstruction(selector_setup):
    user = selector_setup['user']
    pos = selector_setup['pos']
    shift = selector_setup['morning_shift']

    staff1 = StaffMember.objects.create(
        staff_number='STF-2026-0010',
        first_name='Khadija',
        last_name='Aden',
        phone_number='+252615000010',
        position=pos,
        hire_date=datetime.date(2026, 9, 1),
        status=StaffStatus.ACTIVE
    )
    staff1.shifts.add(shift)

    # 1. No status changes -> default ACTIVE
    status_map = staff_status_on([staff1.id], datetime.date(2026, 9, 15))
    assert status_map[staff1.id] == StaffStatus.ACTIVE

    # 2. Add status changes with specific timestamps in Mogadishu
    # Change on 2026-09-20 at 10:00 Mogadishu time: ON_LEAVE
    dt1 = datetime.datetime(2026, 9, 20, 10, 0, tzinfo=MOGADISHU_TZ)
    ch1 = StaffStatusChange.objects.create(
        staff=staff1,
        old_status=StaffStatus.ACTIVE,
        new_status=StaffStatus.ON_LEAVE,
        reason='Maternity leave',
        actor=user
    )
    StaffStatusChange.objects.filter(id=ch1.id).update(timestamp=dt1)

    # Change on 2026-10-01 at 08:00 Mogadishu time: ACTIVE
    dt2 = datetime.datetime(2026, 10, 1, 8, 0, tzinfo=MOGADISHU_TZ)
    ch2 = StaffStatusChange.objects.create(
        staff=staff1,
        old_status=StaffStatus.ON_LEAVE,
        new_status=StaffStatus.ACTIVE,
        reason='Returned from leave',
        actor=user
    )
    StaffStatusChange.objects.filter(id=ch2.id).update(timestamp=dt2)

    # Status before 2026-09-20 is ACTIVE
    assert staff_status_on([staff1.id], datetime.date(2026, 9, 19))[staff1.id] == StaffStatus.ACTIVE

    # Status on 2026-09-20 is ON_LEAVE
    assert staff_status_on([staff1.id], datetime.date(2026, 9, 20))[staff1.id] == StaffStatus.ON_LEAVE

    # Status on 2026-09-25 is ON_LEAVE
    assert staff_status_on([staff1.id], datetime.date(2026, 9, 25))[staff1.id] == StaffStatus.ON_LEAVE

    # Status on 2026-10-01 is ACTIVE
    assert staff_status_on([staff1.id], datetime.date(2026, 10, 1))[staff1.id] == StaffStatus.ACTIVE

    # Local date boundary check: change at 23:59 on 2026-10-05 in Mogadishu (which is 20:59 UTC on 2026-10-05)
    dt3 = datetime.datetime(2026, 10, 5, 23, 59, tzinfo=MOGADISHU_TZ)
    ch3 = StaffStatusChange.objects.create(
        staff=staff1,
        old_status=StaffStatus.ACTIVE,
        new_status=StaffStatus.SUSPENDED,
        reason='Disciplinary review',
        actor=user
    )
    StaffStatusChange.objects.filter(id=ch3.id).update(timestamp=dt3)

    assert staff_status_on([staff1.id], datetime.date(2026, 10, 5))[staff1.id] == StaffStatus.SUSPENDED
    assert staff_status_on([staff1.id], datetime.date(2026, 10, 4))[staff1.id] == StaffStatus.ACTIVE


def test_expected_staff_roster_and_not_included(selector_setup):
    user = selector_setup['user']
    pos = selector_setup['pos']
    morning = selector_setup['morning_shift']
    afternoon = selector_setup['afternoon_shift']
    ref_date = datetime.date(2026, 10, 5)

    # 1. Normal active staff in morning shift -> expected
    staff_active = StaffMember.objects.create(
        staff_number='STF-2026-0021',
        first_name='Abdirahman',
        last_name='Farah',
        phone_number='+252615000021',
        position=pos,
        hire_date=datetime.date(2026, 9, 1),
        status=StaffStatus.ACTIVE
    )
    staff_active.shifts.add(morning)

    # 2. Staff on leave in morning shift -> expected with status ON_LEAVE
    staff_leave = StaffMember.objects.create(
        staff_number='STF-2026-0022',
        first_name='Fatima',
        last_name='Hassan',
        phone_number='+252615000022',
        position=pos,
        hire_date=datetime.date(2026, 9, 1),
        status=StaffStatus.ACTIVE
    )
    staff_leave.shifts.add(morning)
    ch_leave = StaffStatusChange.objects.create(
        staff=staff_leave,
        old_status=StaffStatus.ACTIVE,
        new_status=StaffStatus.ON_LEAVE,
        reason='Medical leave',
        actor=user
    )
    StaffStatusChange.objects.filter(id=ch_leave.id).update(
        timestamp=datetime.datetime(2026, 10, 1, 10, 0, tzinfo=MOGADISHU_TZ)
    )

    # 3. Staff suspended on date -> not_included (SUSPENDED)
    staff_susp = StaffMember.objects.create(
        staff_number='STF-2026-0023',
        first_name='Bilal',
        last_name='Osman',
        phone_number='+252615000023',
        position=pos,
        hire_date=datetime.date(2026, 9, 1),
        status=StaffStatus.ACTIVE
    )
    staff_susp.shifts.add(morning)
    ch_susp = StaffStatusChange.objects.create(
        staff=staff_susp,
        old_status=StaffStatus.ACTIVE,
        new_status=StaffStatus.SUSPENDED,
        reason='Investigation',
        actor=user
    )
    StaffStatusChange.objects.filter(id=ch_susp.id).update(
        timestamp=datetime.datetime(2026, 10, 2, 10, 0, tzinfo=MOGADISHU_TZ)
    )

    # 4. Staff not hired yet -> not_included (NOT_HIRED_YET)
    staff_future = StaffMember.objects.create(
        staff_number='STF-2026-0024',
        first_name='Dahir',
        last_name='Mohamed',
        phone_number='+252615000024',
        position=pos,
        hire_date=datetime.date(2026, 10, 10),
        status=StaffStatus.ACTIVE
    )
    staff_future.shifts.add(morning)

    # 5. Staff with end_date before date -> not_included (LEFT)
    staff_left = StaffMember.objects.create(
        staff_number='STF-2026-0025',
        first_name='Ebyan',
        last_name='Nur',
        phone_number='+252615000025',
        position=pos,
        hire_date=datetime.date(2026, 8, 1),
        end_date=datetime.date(2026, 9, 30),
        status=StaffStatus.LEFT
    )
    staff_left.shifts.add(morning)

    # 6. Staff in afternoon shift only -> not listed at all
    staff_other = StaffMember.objects.create(
        staff_number='STF-2026-0026',
        first_name='Fartun',
        last_name='Salad',
        phone_number='+252615000026',
        position=pos,
        hire_date=datetime.date(2026, 9, 1),
        status=StaffStatus.ACTIVE
    )
    staff_other.shifts.add(afternoon)

    # 7. Archived staff -> not listed
    staff_arch = StaffMember.objects.create(
        staff_number='STF-2026-0027',
        first_name='Guled',
        last_name='Qasim',
        phone_number='+252615000027',
        position=pos,
        hire_date=datetime.date(2026, 9, 1),
        status=StaffStatus.ACTIVE,
        is_archived=True
    )
    staff_arch.shifts.add(morning)

    # Run selector
    res = expected_staff(ref_date, morning)
    expected = res.expected
    not_included = res.not_included

    expected_ids = {e.staff_id for e in expected}
    assert staff_active.id in expected_ids
    assert staff_leave.id in expected_ids

    # Check staff_leave status
    leave_item = next(e for e in expected if e.staff_id == staff_leave.id)
    assert leave_item.status_on_date == StaffStatus.ON_LEAVE

    active_item = next(e for e in expected if e.staff_id == staff_active.id)
    assert active_item.status_on_date == StaffStatus.ACTIVE

    # Check not_included
    not_inc_map = {n.staff_id: n.reason for n in not_included}
    assert not_inc_map[staff_susp.id] == 'SUSPENDED'
    assert not_inc_map[staff_future.id] == 'NOT_HIRED_YET'
    assert not_inc_map[staff_left.id] == 'LEFT'

    # Verify staff from other shift and archived staff are not in either list
    all_seen = expected_ids.union(not_inc_map.keys())
    assert staff_other.id not in all_seen
    assert staff_arch.id not in all_seen


def test_staff_expected_dates(selector_setup, monkeypatch):
    from apps.attendance import staff_selectors
    monkeypatch.setattr(staff_selectors, 'get_today', lambda: datetime.date(2026, 10, 15))

    user = selector_setup['user']
    pos = selector_setup['pos']
    morning = selector_setup['morning_shift']
    afternoon = selector_setup['afternoon_shift']

    # Staff works BOTH morning and afternoon shifts
    staff = StaffMember.objects.create(
        staff_number='STF-2026-0030',
        first_name='Halima',
        last_name='Ali',
        phone_number='+252615000030',
        position=pos,
        hire_date=datetime.date(2026, 10, 5),  # Monday
        status=StaffStatus.ACTIVE
    )
    staff.shifts.add(morning, afternoon)

    # Range: 2026-10-05 (Mon) to 2026-10-09 (Fri) -> 5 teaching days
    # Staff has 2 shifts, so 5 days * 2 shifts = 10 expected shift-days
    dates = staff_expected_dates(staff, start=datetime.date(2026, 10, 5), end=datetime.date(2026, 10, 9))
    assert len(dates) == 10

    # Closure on Wednesday 2026-10-07 for MORNING shift only
    SchoolClosure.objects.create(
        start_date=datetime.date(2026, 10, 7),
        end_date=datetime.date(2026, 10, 7),
        reason='Morning inspection',
        shift=morning,
        created_by=user
    )

    dates_after_closure = staff_expected_dates(staff, start=datetime.date(2026, 10, 5), end=datetime.date(2026, 10, 9))
    # Morning Wednesday removed, afternoon Wednesday remains -> 9 items
    assert len(dates_after_closure) == 9
    wed_shifts = [d.shift.code for d in dates_after_closure if d.date == datetime.date(2026, 10, 7)]
    assert wed_shifts == ['AFTN']

    # Special working day on Saturday 2026-10-10 (not a teaching day) with SUBMITTED session
    StaffAttendanceSession.objects.create(
        date=datetime.date(2026, 10, 10),
        shift=morning,
        status=SessionStatus.SUBMITTED,
        is_special_day=True,
        special_day_reason='Saturday Workshop',
        opened_by=user
    )
    dates_with_special = staff_expected_dates(staff, start=datetime.date(2026, 10, 5), end=datetime.date(2026, 10, 10))
    # 9 from weekdays + 1 from Saturday morning special day = 10
    assert len(dates_with_special) == 10
    sat_items = [d for d in dates_with_special if d.date == datetime.date(2026, 10, 10)]
    assert len(sat_items) == 1
    assert sat_items[0].shift == morning

    # Check future dates capped at today (2026-10-15)
    dates_future = staff_expected_dates(staff, start=datetime.date(2026, 10, 12), end=datetime.date(2026, 10, 20))
    # Oct 12 (Mon), 13 (Tue), 14 (Wed), 15 (Thu) are <= today. Fri 16 and next week are > today.
    # 4 teaching days * 2 shifts = 8 items
    assert len(dates_future) == 8
    assert all(d.date <= datetime.date(2026, 10, 15) for d in dates_future)


def test_closure_service_rejects_conflicting_staff_and_student_sessions(selector_setup):
    user = selector_setup['user']
    morning = selector_setup['morning_shift']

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
        shift=morning,
        capacity=35
    )

    # 1. Submitted student session on 2026-10-06
    AttendanceSession.objects.create(
        section=section,
        date=datetime.date(2026, 10, 6),
        status=SessionStatus.SUBMITTED,
        opened_by=user
    )

    # 2. Submitted staff session on 2026-10-07
    StaffAttendanceSession.objects.create(
        shift=morning,
        date=datetime.date(2026, 10, 7),
        status=SessionStatus.SUBMITTED,
        opened_by=user
    )

    # Attempting to create a closure over 2026-10-06 to 2026-10-07 must list BOTH conflicts
    with pytest.raises(ValidationError) as exc:
        create_closure(
            start_date=datetime.date(2026, 10, 5),
            end_date=datetime.date(2026, 10, 8),
            reason='School Event',
            shift=morning,
            actor=user
        )
    err_msg = str(exc.value)
    assert "submitted attendance sessions exist" in err_msg
    assert "Grade 1A on 2026-10-06" in err_msg
    assert "Staff (Morning Shift) on 2026-10-07" in err_msg
