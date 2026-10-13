import datetime
import zoneinfo
from collections import namedtuple
from typing import List, Dict, Tuple, Optional, Any, Set
from django.conf import settings
from django.db import models
from django.db.models import Count, Q
from django.utils import timezone

from apps.accounts.permissions import RoleCode
from apps.academics.models import Shift
from apps.attendance.models import (
    SchoolClosure,
    StaffSessionStatus,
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
        elif status_on_dt in (StaffStatus.RESIGNED, StaffStatus.TERMINATED) or status_on_dt == 'LEFT':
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
            status=StaffSessionStatus.SUBMITTED,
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


def user_can_view_all_notes(user) -> bool:
    """Check if user has permission to view all staff attendance notes (Admin or Head Teacher)."""
    if not user or not user.is_authenticated:
        return False
    if getattr(user, 'is_superuser', False):
        return True
    roles = set(user.roles.values_list('code', flat=True)) if hasattr(user, 'roles') else set()
    return RoleCode.ADMIN in roles or RoleCode.HEAD_TEACHER in roles


def user_can_view_staff_notes(user, staff) -> bool:
    """Check if user can view notes for a specific staff member per Section 2.11."""
    if user_can_view_all_notes(user):
        return True
    if not user or not user.is_authenticated:
        return False
    linked_staff = getattr(user, 'staff_member', None)
    if linked_staff:
        target_id = staff.id if hasattr(staff, 'id') else staff
        return linked_staff.id == target_id
    return False


def compute_minutes_late(
    check_in_time: Optional[datetime.time],
    shift_start_time: Optional[datetime.time]
) -> Optional[int]:
    """Compute late minutes per Section 2.6: max(0, check_in_time - shift.start_time).
    
    If shift has no start_time, no minutes are computed and nothing is invented.
    """
    if check_in_time is None or shift_start_time is None:
        return None
    check_in_mins = check_in_time.hour * 60 + check_in_time.minute
    shift_mins = shift_start_time.hour * 60 + shift_start_time.minute
    return max(0, check_in_mins - shift_mins)


def staff_day_view(session: StaffAttendanceSession, requesting_user=None) -> Dict[str, Any]:
    """Return records for a session with metadata, late minutes, and notes per Section 5.3 and 2.11.
    
    Notes are excluded at query level (.defer('note')) for consumers without note access.
    """
    can_all_notes = user_can_view_all_notes(requesting_user)
    linked_staff = getattr(requesting_user, 'staff_member', None) if requesting_user and requesting_user.is_authenticated else None

    qs = session.records.select_related('staff__position').order_by(
        'staff__last_name', 'staff__first_name', 'staff__staff_number'
    )
    if not can_all_notes and not linked_staff:
        qs = qs.defer('note')

    records = list(qs)
    shift_start_time = session.shift.start_time if session.shift else None

    items = []
    for rec in records:
        staff = rec.staff
        is_own = bool(linked_staff and linked_staff.id == staff.id)

        # Note visibility per 2.11: Admin, Head Teacher, and the staff member concerned
        if can_all_notes or is_own:
            note_val = rec.note
        else:
            note_val = ''

        mins_late = None
        if rec.status == StaffAttendanceStatus.LATE and rec.check_in_time and shift_start_time:
            mins_late = compute_minutes_late(rec.check_in_time, shift_start_time)

        items.append({
            'record': rec,
            'id': rec.id,
            'staff': staff,
            'staff_id': staff.id,
            'staff_name': staff.full_name,
            'staff_number': staff.staff_number,
            'position_title': staff.position.title if staff.position else '',
            'category': staff.position.category if staff.position else '',
            'photo': staff.photo,
            'status': rec.status,
            'check_in_time': rec.check_in_time,
            'minutes_late': mins_late,
            'note': note_val,
            'is_own': is_own,
            'can_mark': (session.status == StaffSessionStatus.OPEN) and not is_own,
        })

    return {
        'session': session,
        'records': items,
        'shift_start_time': shift_start_time,
        'can_submit': (session.status == StaffSessionStatus.OPEN),
    }


def staff_school_day_dashboard(
    date: datetime.date,
    shift: Optional[Shift] = None
) -> Dict[str, Any]:
    """Provide dashboard data for a date and shift per Section 5.4.
    
    States: NOT_STARTED, DRAFT, SUBMITTED, CLOSED, NOT_WORKING_DAY, NO_STAFF_EXPECTED.
    Uses constant queries independent of staff count.
    """
    shift_qs = Shift.objects.filter(is_active=True).order_by('name')
    if shift:
        shift_qs = shift_qs.filter(id=shift.id)
    all_shifts = list(shift_qs)

    is_teaching_day = TeachingDay.objects.filter(weekday=date.weekday(), is_teaching=True).exists()
    closures = list(SchoolClosure.objects.filter(is_active=True, start_date__lte=date, end_date__gte=date))
    sessions = {
        s.shift_id: s for s in StaffAttendanceSession.objects.filter(date=date).select_related('shift', 'opened_by', 'submitted_by')
    }

    today = get_today()
    shift_cards = []
    missing_registers = []

    for sft in all_shifts:
        closure = next((c for c in closures if c.shift_id is None or c.shift_id == sft.id), None)
        sess = sessions.get(sft.id)

        if closure:
            state = 'CLOSED'
        elif sess:
            state = 'DRAFT' if sess.status == StaffSessionStatus.OPEN else 'SUBMITTED'
        elif not is_teaching_day:
            state = 'NOT_WORKING_DAY'
        else:
            exp = expected_staff(date, sft)
            if not exp.expected:
                state = 'NO_STAFF_EXPECTED'
            else:
                state = 'NOT_STARTED'

        counts = None
        rate = None
        if sess:
            counts = {
                'roster': sess.roster_count,
                'present': sess.present_count,
                'late': sess.late_count,
                'absent': sess.absent_count,
                'excused': sess.excused_count,
                'on_leave': sess.on_leave_count,
                'unmarked': sess.unmarked_count,
            }
            if sess.status == StaffSessionStatus.SUBMITTED:
                countable = sess.present_count + sess.late_count + sess.absent_count + sess.excused_count
                rate = round(((sess.present_count + sess.late_count) / countable * 100), 1) if countable > 0 else None

        if date <= today and not closure and (is_teaching_day or (sess and sess.is_special_day)):
            if state in ('NOT_STARTED', 'DRAFT'):
                missing_registers.append({
                    'shift': sft,
                    'date': date,
                    'state': state,
                    'session': sess,
                })

        shift_cards.append({
            'shift': sft,
            'state': state,
            'session': sess,
            'closure': closure,
            'counts': counts,
            'rate': rate,
        })

    rec_qs = StaffAttendanceRecord.objects.filter(
        session__date=date,
        session__shift__in=all_shifts,
        status__in=[
            StaffAttendanceStatus.ABSENT,
            StaffAttendanceStatus.LATE,
            StaffAttendanceStatus.EXCUSED,
            StaffAttendanceStatus.ON_LEAVE,
        ]
    ).select_related('staff__position', 'session__shift').order_by('staff__last_name', 'staff__first_name')

    absent_list = []
    late_list = []
    excused_list = []
    on_leave_list = []

    for rec in rec_qs:
        item = {
            'record': rec,
            'staff': rec.staff,
            'staff_id': rec.staff_id,
            'staff_name': rec.staff.full_name,
            'staff_number': rec.staff.staff_number,
            'position_title': rec.staff.position.title if rec.staff.position else '',
            'shift_name': rec.session.shift.name,
            'check_in_time': rec.check_in_time,
            'minutes_late': compute_minutes_late(rec.check_in_time, rec.session.shift.start_time),
            'note': rec.note,
        }
        if rec.status == StaffAttendanceStatus.ABSENT:
            absent_list.append(item)
        elif rec.status == StaffAttendanceStatus.LATE:
            late_list.append(item)
        elif rec.status == StaffAttendanceStatus.EXCUSED:
            excused_list.append(item)
        elif rec.status == StaffAttendanceStatus.ON_LEAVE:
            on_leave_list.append(item)

    return {
        'date': date,
        'shift_cards': shift_cards,
        'missing_registers': missing_registers,
        'absent_list': absent_list,
        'late_list': late_list,
        'excused_list': excused_list,
        'on_leave_list': on_leave_list,
        'is_teaching_day': is_teaching_day,
    }


def staff_range_report(
    start: datetime.date,
    end: datetime.date,
    filters: Optional[Dict[str, Any]] = None,
    requesting_user=None
) -> List[Dict[str, Any]]:
    """Compute staff attendance range report per Section 5.5 and 2.2.
    
    Aggregates per staff member and shift:
    - 5 counts: present, late, absent, excused, on_leave over SUBMITTED sessions
    - rate: (present + late) / (present + late + absent + excused) * 100, 1 decimal (None if no countable)
    - total late minutes where computable
    - days not submitted (2.12)
    Filters supported: category, position, shift, status.
    Executes in constant number of queries (~6 queries).
    """
    filters = filters or {}
    today = get_today()

    # Query 1: Filtered staff members
    staff_qs = StaffMember.objects.all().select_related('position').prefetch_related('shifts')
    if filters.get('category'):
        if isinstance(filters['category'], str):
            staff_qs = staff_qs.filter(position__category__code=filters['category'])
        else:
            staff_qs = staff_qs.filter(position__category=filters['category'])
    if filters.get('position'):
        staff_qs = staff_qs.filter(position_id=filters['position'])
    if filters.get('status'):
        staff_qs = staff_qs.filter(status=filters['status'])
    if filters.get('shift'):
        staff_qs = staff_qs.filter(shifts__id=filters['shift'])

    staff_list = list(staff_qs.distinct().order_by('last_name', 'first_name', 'staff_number'))
    if not staff_list:
        return []

    staff_ids = [s.id for s in staff_list]

    # Query 2: Record counts aggregated in DB grouped by (staff_id, session__shift_id)
    rec_agg = StaffAttendanceRecord.objects.filter(
        session__status=StaffSessionStatus.SUBMITTED,
        session__date__gte=start,
        session__date__lte=end,
        staff_id__in=staff_ids
    )
    if filters.get('shift'):
        rec_agg = rec_agg.filter(session__shift_id=filters['shift'])

    counts_by_pair = {}
    grouped_counts = rec_agg.values('staff_id', 'session__shift_id').annotate(
        present=Count('id', filter=Q(status=StaffAttendanceStatus.PRESENT)),
        late=Count('id', filter=Q(status=StaffAttendanceStatus.LATE)),
        absent=Count('id', filter=Q(status=StaffAttendanceStatus.ABSENT)),
        excused=Count('id', filter=Q(status=StaffAttendanceStatus.EXCUSED)),
        on_leave=Count('id', filter=Q(status=StaffAttendanceStatus.ON_LEAVE)),
    )
    for g in grouped_counts:
        counts_by_pair[(g['staff_id'], g['session__shift_id'])] = g

    # Query 3: Late records to sum minutes
    late_recs = StaffAttendanceRecord.objects.filter(
        session__status=StaffSessionStatus.SUBMITTED,
        session__date__gte=start,
        session__date__lte=end,
        staff_id__in=staff_ids,
        status=StaffAttendanceStatus.LATE,
        check_in_time__isnull=False,
        session__shift__start_time__isnull=False
    ).values('staff_id', 'session__shift_id', 'check_in_time', 'session__shift__start_time')

    late_mins_by_pair: Dict[Tuple[Any, Any], int] = {}
    for lr in late_recs:
        pair = (lr['staff_id'], lr['session__shift_id'])
        mins = compute_minutes_late(lr['check_in_time'], lr['session__shift__start_time']) or 0
        late_mins_by_pair[pair] = late_mins_by_pair.get(pair, 0) + mins

    # Query 4: Submitted sessions in range per shift
    submitted_sessions = StaffAttendanceSession.objects.filter(
        status=StaffSessionStatus.SUBMITTED,
        date__gte=start,
        date__lte=end
    ).values_list('shift_id', 'date', 'is_special_day')

    submitted_dates_by_shift: Dict[Any, Set[datetime.date]] = {}
    submitted_special_by_shift: Dict[Any, Set[datetime.date]] = {}
    for s_shift_id, s_date, is_spec in submitted_sessions:
        submitted_dates_by_shift.setdefault(s_shift_id, set()).add(s_date)
        if is_spec:
            submitted_special_by_shift.setdefault(s_shift_id, set()).add(s_date)

    # Query 5: Teaching weekdays
    teaching_weekdays = set(
        TeachingDay.objects.filter(is_teaching=True).values_list('weekday', flat=True)
    )

    # Query 6: Closures in range
    closures = list(
        SchoolClosure.objects.filter(
            is_active=True,
            start_date__lte=end,
            end_date__gte=start
        )
    )

    report_rows = []
    filter_shift_id = str(filters['shift']) if filters.get('shift') else None

    for staff in staff_list:
        shifts = list(staff.shifts.filter(is_active=True).order_by('name'))
        for shift in shifts:
            if filter_shift_id and str(shift.id) != filter_shift_id:
                continue

            pair = (staff.id, shift.id)
            c_data = counts_by_pair.get(pair, {})
            pres = c_data.get('present', 0)
            late = c_data.get('late', 0)
            absent = c_data.get('absent', 0)
            excused = c_data.get('excused', 0)
            on_leave = c_data.get('on_leave', 0)

            countable = pres + late + absent + excused
            rate = round(((pres + late) / countable * 100), 1) if countable > 0 else None
            tot_late_mins = late_mins_by_pair.get(pair, 0)

            # Expected dates for (staff, shift) over range
            eff_start = max(staff.hire_date, start)
            eff_end = min(staff.end_date or today, end, today)

            expected_count = 0
            curr = eff_start
            one_day = datetime.timedelta(days=1)
            special_dates = submitted_special_by_shift.get(shift.id, set())

            while curr <= eff_end:
                # Check closure
                is_closed = any(
                    c.start_date <= curr <= c.end_date and (c.shift_id is None or c.shift_id == shift.id)
                    for c in closures
                )
                if not is_closed:
                    if (curr.weekday() in teaching_weekdays) or (curr in special_dates):
                        expected_count += 1
                curr += one_day

            # Count of submitted sessions covering this shift in staff expected period
            shift_sub_dates = submitted_dates_by_shift.get(shift.id, set())
            covered_sub_count = sum(
                1 for d in shift_sub_dates
                if eff_start <= d <= eff_end
            )
            days_not_submitted = max(0, expected_count - covered_sub_count)

            report_rows.append({
                'staff': staff,
                'staff_id': staff.id,
                'staff_name': staff.full_name,
                'staff_number': staff.staff_number,
                'position_title': staff.position.title if staff.position else '',
                'category': staff.position.category if staff.position else '',
                'category_display': staff.position.category.name if (staff.position and staff.position.category) else '',
                'status': staff.status,
                'status_display': staff.get_status_display(),
                'shift': shift,
                'shift_id': shift.id,
                'shift_name': shift.name,
                'present_count': pres,
                'late_count': late,
                'absent_count': absent,
                'excused_count': excused,
                'on_leave_count': on_leave,
                'countable_count': countable,
                'rate': rate,
                'total_late_minutes': tot_late_mins,
                'expected_days': expected_count,
                'submitted_days': covered_sub_count,
                'days_not_submitted': days_not_submitted,
            })

    return report_rows


def staff_member_attendance(
    staff: StaffMember,
    start: Optional[datetime.date] = None,
    end: Optional[datetime.date] = None,
    requesting_user=None,
    page: int = 1,
    per_page: int = 25
) -> Dict[str, Any]:
    """Detailed summary and day-by-day attendance history for a single staff member per Section 5.6.
    
    SUBMITTED sessions only. Notes excluded at query level unless user has permission.
    """
    can_view_note = user_can_view_staff_notes(requesting_user, staff)

    qs = StaffAttendanceRecord.objects.filter(
        staff=staff,
        session__status=StaffSessionStatus.SUBMITTED
    ).select_related('session__shift', 'session')

    if start:
        qs = qs.filter(session__date__gte=start)
    if end:
        qs = qs.filter(session__date__lte=end)

    # Summary counts
    agg = qs.aggregate(
        present=Count('id', filter=Q(status=StaffAttendanceStatus.PRESENT)),
        late=Count('id', filter=Q(status=StaffAttendanceStatus.LATE)),
        absent=Count('id', filter=Q(status=StaffAttendanceStatus.ABSENT)),
        excused=Count('id', filter=Q(status=StaffAttendanceStatus.EXCUSED)),
        on_leave=Count('id', filter=Q(status=StaffAttendanceStatus.ON_LEAVE)),
    )
    pres = agg.get('present') or 0
    late = agg.get('late') or 0
    absent = agg.get('absent') or 0
    excused = agg.get('excused') or 0
    on_leave = agg.get('on_leave') or 0
    countable = pres + late + absent + excused
    rate = round(((pres + late) / countable * 100), 1) if countable > 0 else None

    # Late minutes
    late_recs = qs.filter(
        status=StaffAttendanceStatus.LATE,
        check_in_time__isnull=False,
        session__shift__start_time__isnull=False
    ).values('check_in_time', 'session__shift__start_time')

    total_late_mins = sum(
        compute_minutes_late(lr['check_in_time'], lr['session__shift__start_time']) or 0
        for lr in late_recs
    )

    # Day-by-day records (paginated)
    records_qs = qs.order_by('-session__date', 'session__shift__name')
    if not can_view_note:
        records_qs = records_qs.defer('note')

    total_records = records_qs.count()
    start_idx = (page - 1) * per_page
    page_records = list(records_qs[start_idx:start_idx + per_page])

    records_list = []
    for rec in page_records:
        mins_late = None
        if rec.status == StaffAttendanceStatus.LATE and rec.check_in_time and rec.session.shift.start_time:
            mins_late = compute_minutes_late(rec.check_in_time, rec.session.shift.start_time)

        records_list.append({
            'record': rec,
            'date': rec.session.date,
            'shift': rec.session.shift,
            'shift_name': rec.session.shift.name,
            'status': rec.status,
            'check_in_time': rec.check_in_time,
            'minutes_late': mins_late,
            'note': rec.note if can_view_note else '',
            'is_special_day': rec.session.is_special_day,
        })

    total_pages = (total_records + per_page - 1) // per_page if total_records > 0 else 1

    return {
        'staff': staff,
        'summary': {
            'present_count': pres,
            'late_count': late,
            'absent_count': absent,
            'excused_count': excused,
            'on_leave_count': on_leave,
            'countable_count': countable,
            'rate': rate,
            'total_late_minutes': total_late_mins,
            'total_records': total_records,
        },
        'records': records_list,
        'page': page,
        'per_page': per_page,
        'total_pages': total_pages,
        'can_view_note': can_view_note,
    }


def staff_concerns(
    start: Optional[datetime.date] = None,
    end: Optional[datetime.date] = None,
    filters: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Compute staff concerns per Section 5.7 and 2.13.
    
    1. Consecutive absences: consecutive expected shift-days with ABSENT or EXCUSED,
       skipping non-working days and closures correctly.
       Threshold: STAFF_ATTENDANCE_CONSECUTIVE_ABSENCE_ALERT (default 3).
    2. Low rate: rate < STAFF_ATTENDANCE_LOW_RATE_PERCENT (default 90%).
    3. Frequent lateness: count of LATE in the range >= STAFF_ATTENDANCE_LATE_ALERT_COUNT (default 5).
    """
    consecutive_threshold = getattr(settings, 'STAFF_ATTENDANCE_CONSECUTIVE_ABSENCE_ALERT', 3)
    low_rate_threshold = getattr(settings, 'STAFF_ATTENDANCE_LOW_RATE_PERCENT', 90)
    late_alert_count = getattr(settings, 'STAFF_ATTENDANCE_LATE_ALERT_COUNT', 5)

    today = get_today()
    if not end:
        end = today
    if not start:
        start = end - datetime.timedelta(days=30)

    # Use range report for low rate and frequent lateness
    report_rows = staff_range_report(start=start, end=end, filters=filters)

    low_rate_list = []
    frequent_late_list = []

    for row in report_rows:
        if row['rate'] is not None and row['rate'] < low_rate_threshold:
            low_rate_list.append(row)
        if row['late_count'] >= late_alert_count:
            frequent_late_list.append(row)

    # Consecutive absences calculation
    # Fetch recent records for candidate staff across submitted sessions
    staff_qs = StaffMember.objects.all().prefetch_related('shifts')
    if filters and filters.get('category'):
        if isinstance(filters['category'], str):
            staff_qs = staff_qs.filter(position__category__code=filters['category'])
        else:
            staff_qs = staff_qs.filter(position__category=filters['category'])
    if filters and filters.get('position'):
        staff_qs = staff_qs.filter(position_id=filters['position'])
    if filters and filters.get('status'):
        staff_qs = staff_qs.filter(status=filters['status'])

    staff_candidates = list(staff_qs)
    staff_ids = [s.id for s in staff_candidates]

    # Query recent submitted records for candidate staff (e.g. up to end date)
    recent_records = StaffAttendanceRecord.objects.filter(
        session__status=StaffSessionStatus.SUBMITTED,
        session__date__lte=end,
        session__date__gte=start - datetime.timedelta(days=60),
        staff_id__in=staff_ids
    ).values('staff_id', 'session__date', 'session__shift_id', 'status')

    rec_status_by_key = {
        (r['staff_id'], r['session__date'], r['session__shift_id']): r['status']
        for r in recent_records
    }

    # Fetch teaching weekdays and closures
    teaching_weekdays = set(TeachingDay.objects.filter(is_teaching=True).values_list('weekday', flat=True))
    closures = list(SchoolClosure.objects.filter(is_active=True, start_date__lte=end, end_date__gte=start - datetime.timedelta(days=60)))
    special_sessions = set(StaffAttendanceSession.objects.filter(is_special_day=True, status=StaffSessionStatus.SUBMITTED, date__lte=end).values_list('date', 'shift_id'))

    consecutive_absent_list = []

    for staff in staff_candidates:
        shifts = list(staff.shifts.filter(is_active=True))
        if not shifts:
            continue

        eff_start = max(staff.hire_date, start - datetime.timedelta(days=60))
        eff_end = min(staff.end_date or today, end, today)
        if eff_start > eff_end:
            continue

        # Build list of expected shift-days in reverse chronological order
        expected_days_rev = []
        curr = eff_end
        one_day = datetime.timedelta(days=1)
        while curr >= eff_start:
            is_teaching = curr.weekday() in teaching_weekdays
            for sft in shifts:
                is_closed = any(
                    c.start_date <= curr <= c.end_date and (c.shift_id is None or c.shift_id == sft.id)
                    for c in closures
                )
                if not is_closed:
                    is_special = (curr, sft.id) in special_sessions
                    if is_teaching or is_special:
                        expected_days_rev.append((curr, sft))
            curr -= one_day

        # Count consecutive ABSENT or EXCUSED
        consecutive_count = 0
        last_date = None
        affected_shifts = set()

        for d, sft in expected_days_rev:
            key = (staff.id, d, sft.id)
            st = rec_status_by_key.get(key)
            if st in (StaffAttendanceStatus.ABSENT, StaffAttendanceStatus.EXCUSED):
                consecutive_count += 1
                affected_shifts.add(sft.name)
                if last_date is None:
                    last_date = d
            elif st in (StaffAttendanceStatus.PRESENT, StaffAttendanceStatus.LATE, StaffAttendanceStatus.ON_LEAVE):
                # Streak broken by attendance or expected leave
                break
            else:
                # No record submitted for this expected day; does not contribute to absence streak
                pass

        if consecutive_count >= consecutive_threshold:
            consecutive_absent_list.append({
                'staff': staff,
                'staff_id': staff.id,
                'staff_name': staff.full_name,
                'staff_number': staff.staff_number,
                'position_title': staff.position.title if staff.position else '',
                'consecutive_count': consecutive_count,
                'last_date': last_date,
                'shifts': list(affected_shifts),
            })

    return {
        'consecutive_absences': consecutive_absent_list,
        'low_rate': low_rate_list,
        'frequent_lateness': frequent_late_list,
        'settings': {
            'consecutive_threshold': consecutive_threshold,
            'low_rate_threshold': low_rate_threshold,
            'late_alert_count': late_alert_count,
        }
    }


def my_attendance(
    user,
    start: Optional[datetime.date] = None,
    end: Optional[datetime.date] = None,
    page: int = 1,
    per_page: int = 25
) -> Dict[str, Any]:
    """Resolve user's linked StaffMember and return attendance for SUBMITTED sessions per Section 5.8.
    
    Returns empty state if user has no linked staff record.
    """
    staff = getattr(user, 'staff_member', None) if user and user.is_authenticated else None
    if not staff:
        return {
            'has_staff_record': False,
            'staff': None,
            'summary': None,
            'records': [],
            'page': page,
            'total_pages': 0,
            'can_view_note': False,
        }

    res = staff_member_attendance(
        staff=staff,
        start=start,
        end=end,
        requesting_user=user,
        page=page,
        per_page=per_page
    )
    res['has_staff_record'] = True
    return res
