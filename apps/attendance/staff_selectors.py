import datetime
import zoneinfo
from collections import namedtuple
from typing import List, Dict, Tuple, Optional, Any, Set
from django.db import models
from django.utils import timezone

from apps.academics.models import Shift
from apps.attendance.models import (
    SchoolClosure,
    SessionStatus,
    StaffAttendanceSession,
    StaffAttendanceRecord,
    StaffAttendanceStatus,
)
from apps.core.clock import get_today
from apps.staff.models import StaffMember, StaffStatus, StaffStatusChange
from apps.timetable.models import TeachingDay

MOGADISHU_TZ = zoneinfo.ZoneInfo("Africa/Mogadishu")


class ExpectedStaffItem:
    """Represents a staff member in the expected roster."""
    def __init__(self, staff: StaffMember, status_on_date: str):
        self.staff = staff
        self.staff_id = staff.id
        self.staff_number = staff.staff_number
        self.first_name = staff.first_name
        self.last_name = staff.last_name
        self.full_name = staff.full_name
        self.display_name = staff.display_name
        self.position = staff.position
        self.position_title = staff.position.title if staff.position else ''
        self.category = staff.category
        self.photo = staff.photo
        self.status_on_date = status_on_date

    def __getitem__(self, key: str):
        return getattr(self, key)

    def get(self, key: str, default: Any = None):
        return getattr(self, key, default)


class NotIncludedStaffItem:
    """Represents a staff member not included in the expected roster with reason."""
    def __init__(self, staff: StaffMember, reason: str, description: str):
        self.staff = staff
        self.staff_id = staff.id
        self.staff_number = staff.staff_number
        self.first_name = staff.first_name
        self.last_name = staff.last_name
        self.full_name = staff.full_name
        self.display_name = staff.display_name
        self.position = staff.position
        self.position_title = staff.position.title if staff.position else ''
        self.reason = reason
        self.description = description

    def __getitem__(self, key: str):
        return getattr(self, key)

    def get(self, key: str, default: Any = None):
        return getattr(self, key, default)


class ExpectedStaffResult(namedtuple('ExpectedStaffResult', ['expected', 'not_included'])):
    """Container for expected_staff result supporting attribute and dict-like access."""
    def __getitem__(self, key):
        if isinstance(key, str):
            if key == 'expected':
                return self.expected
            elif key == 'not_included':
                return self.not_included
            raise KeyError(key)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None):
        if key == 'expected':
            return self.expected
        elif key == 'not_included':
            return self.not_included
        return default


class ExpectedStaffShiftDay(namedtuple('ExpectedStaffShiftDay', ['date', 'shift'])):
    """Represents a date and shift on which staff attendance was expected."""
    pass


def staff_status_on(staff_ids: List[Any], date: datetime.date) -> Dict[Any, str]:
    """Reconstruct staff member status on a specific date per Section 2.4 and 5.1.
    
    The status on a date is reconstructed from StaffStatusChange:
    the last change whose local date (Africa/Mogadishu) is <= date;
    before any change the status is ACTIVE.
    
    Uses a constant number of queries (1 query) for the entire roster.
    """
    if not staff_ids:
        return {}

    # Normalize staff_ids to UUID / ID
    normalized_ids = [s.id if hasattr(s, 'id') else s for s in staff_ids]

    # Cutoff datetime: end of target date in Africa/Mogadishu
    # Any timestamp occurring before the start of (date + 1 day) in Mogadishu occurred on or before date.
    cutoff_dt = datetime.datetime.combine(
        date + datetime.timedelta(days=1),
        datetime.time.min,
        tzinfo=MOGADISHU_TZ
    )

    # Fetch status changes before cutoff in reverse chronological order
    changes = StaffStatusChange.objects.filter(
        staff_id__in=normalized_ids,
        timestamp__lt=cutoff_dt
    ).order_by('staff_id', '-timestamp')

    result: Dict[Any, str] = {}
    for change in changes:
        if change.staff_id not in result:
            result[change.staff_id] = change.new_status

    # For any staff member with no status changes before cutoff, default to ACTIVE
    for s_id in normalized_ids:
        if s_id not in result:
            result[s_id] = StaffStatus.ACTIVE

    return result


def expected_staff(date: datetime.date, shift: Shift) -> ExpectedStaffResult:
    """Return expected staff and not-included staff for a (date, shift) per Section 2.4 and 5.2.
    
    Expected staff:
    - Non-archived StaffMember (is_archived=False) who currently works that shift
    - hire_date <= date and (end_date is null or end_date >= date)
    - Status on date is ACTIVE or ON_LEAVE
    
    Not-included staff:
    - Non-archived StaffMember currently working that shift who does not qualify, with reason:
      * NOT_HIRED_YET (hire_date > date)
      * LEFT (end_date is not null and end_date < date, or status on date is LEFT)
      * SUSPENDED (status on date is SUSPENDED)
    
    Note: Shift membership is the CURRENT one and is not back-dated.
    Uses constant queries (fetching staff with position in 1 query, status_on in 1 query).
    """
    candidates = list(
        StaffMember.objects.filter(
            is_archived=False,
            shifts=shift
        ).select_related('position').order_by('last_name', 'first_name', 'staff_number')
    )

    if not candidates:
        return ExpectedStaffResult(expected=[], not_included=[])

    staff_ids = [c.id for c in candidates]
    status_map = staff_status_on(staff_ids, date)

    expected: List[ExpectedStaffItem] = []
    not_included: List[NotIncludedStaffItem] = []

    for staff in candidates:
        # Check hire date
        if staff.hire_date > date:
            not_included.append(NotIncludedStaffItem(
                staff=staff,
                reason='NOT_HIRED_YET',
                description=f"Hire date ({staff.hire_date}) is after {date}."
            ))
            continue

        # Check end date
        if staff.end_date and staff.end_date < date:
            not_included.append(NotIncludedStaffItem(
                staff=staff,
                reason='LEFT',
                description=f"Employment ended on {staff.end_date}."
            ))
            continue

        # Check status on date
        status_on_dt = status_map.get(staff.id, StaffStatus.ACTIVE)
        if status_on_dt == StaffStatus.SUSPENDED:
            not_included.append(NotIncludedStaffItem(
                staff=staff,
                reason='SUSPENDED',
                description="Staff member was suspended on this date."
            ))
        elif status_on_dt == StaffStatus.LEFT:
            not_included.append(NotIncludedStaffItem(
                staff=staff,
                reason='LEFT',
                description="Staff member had left the school on this date."
            ))
        else:
            # ACTIVE or ON_LEAVE
            expected.append(ExpectedStaffItem(
                staff=staff,
                status_on_date=status_on_dt
            ))

    return ExpectedStaffResult(expected=expected, not_included=not_included)


def staff_expected_dates(
    staff: StaffMember,
    start: Optional[datetime.date] = None,
    end: Optional[datetime.date] = None
) -> List[ExpectedStaffShiftDay]:
    """Calculate expected dates/shifts for a staff member over a range per Section 2.12 and 5.9.
    
    Every date from max(hire_date, range start) to min(end_date, range end, today)
    on which the staff member works at least one shift for which a register could be taken
    (teaching day or SUBMITTED special day, no closure for that shift).
    
    A day counts once per shift worked (e.g. staff working two shifts counts twice).
    """
    today = get_today()
    effective_start = staff.hire_date
    if start:
        effective_start = max(effective_start, start)

    effective_end = today
    if staff.end_date:
        effective_end = min(effective_end, staff.end_date)
    if end:
        effective_end = min(effective_end, end)

    if effective_start > effective_end:
        return []

    shifts = list(staff.shifts.filter(is_active=True))
    if not shifts:
        return []

    shift_ids = [s.id for s in shifts]

    # Teaching weekdays in 1 query
    teaching_weekdays = set(
        TeachingDay.objects.filter(is_teaching=True).values_list('weekday', flat=True)
    )

    # Active closures overlapping the range in 1 query
    closures = list(
        SchoolClosure.objects.filter(
            is_active=True,
            start_date__lte=effective_end,
            end_date__gte=effective_start
        ).filter(
            models.Q(shift__isnull=True) | models.Q(shift_id__in=shift_ids)
        )
    )

    # Submitted special day sessions for staff shifts in 1 query
    special_sessions = set(
        StaffAttendanceSession.objects.filter(
            is_special_day=True,
            status=SessionStatus.SUBMITTED,
            date__gte=effective_start,
            date__lte=effective_end,
            shift_id__in=shift_ids
        ).values_list('date', 'shift_id')
    )

    expected_list: List[ExpectedStaffShiftDay] = []
    curr = effective_start
    one_day = datetime.timedelta(days=1)

    while curr <= effective_end:
        is_teaching_weekday = (curr.weekday() in teaching_weekdays)

        for shift in shifts:
            # Check closure for this shift on curr date
            is_closed = any(
                c.start_date <= curr <= c.end_date and (c.shift_id is None or c.shift_id == shift.id)
                for c in closures
            )
            if is_closed:
                continue

            # Valid if it is a teaching day OR a submitted special day
            is_special = (curr, shift.id) in special_sessions
            if is_teaching_weekday or is_special:
                expected_list.append(ExpectedStaffShiftDay(date=curr, shift=shift))

        curr += one_day

    return expected_list
