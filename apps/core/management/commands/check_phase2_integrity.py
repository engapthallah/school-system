import json
import sys
from typing import List, Dict, Any

from django.core.management.base import BaseCommand
from django.db.models import Count, Q

from apps.accounts.models import User
from apps.academics.models import Shift, Section
from apps.attendance.models import (
    AttendanceSession,
    AttendanceRecord,
    AttendanceStatus,
    SessionStatus,
    SchoolClosure,
    StaffAttendanceSession,
    StaffAttendanceRecord,
    StaffAttendanceStatus,
)
from apps.staff.models import (
    StaffMember,
    StaffStatus,
    PositionCategory,
    ClassTeacherAssignment,
    SubjectTeacherAssignment,
)
from apps.students.models import Enrollment
from apps.timetable.models import (
    TimetableEntry,
    TeachingDay,
    PeriodKind,
)


def check_a_student_session_counts() -> List[str]:
    """Check a: Every student AttendanceSession stored counts equal real record counts by status."""
    offending = []
    sessions = AttendanceSession.objects.all().iterator(chunk_size=500)
    for session in sessions:
        records = AttendanceRecord.objects.filter(session_id=session.id)
        real_roster = records.count()
        real_present = records.filter(status=AttendanceStatus.PRESENT).count()
        real_late = records.filter(status=AttendanceStatus.LATE).count()
        real_absent = records.filter(status=AttendanceStatus.ABSENT).count()
        real_excused = records.filter(status=AttendanceStatus.EXCUSED).count()
        real_unmarked = records.filter(status='UNMARKED').count() if hasattr(AttendanceStatus, 'UNMARKED') else 0

        if (session.roster_count != real_roster or
                session.present_count != real_present or
                session.late_count != real_late or
                session.absent_count != real_absent or
                session.excused_count != real_excused or
                getattr(session, 'unmarked_count', 0) != real_unmarked):
            offending.append(str(session.id))
    return offending


def check_b_staff_session_counts() -> List[str]:
    """Check b: Every StaffAttendanceSession stored counts equal real record counts."""
    offending = []
    sessions = StaffAttendanceSession.objects.all().iterator(chunk_size=500)
    for session in sessions:
        records = StaffAttendanceRecord.objects.filter(session_id=session.id)
        real_roster = records.count()
        real_present = records.filter(status=StaffAttendanceStatus.PRESENT).count()
        real_late = records.filter(status=StaffAttendanceStatus.LATE).count()
        real_absent = records.filter(status=StaffAttendanceStatus.ABSENT).count()
        real_excused = records.filter(status=StaffAttendanceStatus.EXCUSED).count()
        real_on_leave = records.filter(status=StaffAttendanceStatus.ON_LEAVE).count()
        real_unmarked = records.filter(status=StaffAttendanceStatus.UNMARKED).count()

        if (session.roster_count != real_roster or
                session.present_count != real_present or
                session.late_count != real_late or
                session.absent_count != real_absent or
                session.excused_count != real_excused or
                session.on_leave_count != real_on_leave or
                session.unmarked_count != real_unmarked):
            offending.append(str(session.id))
    return offending


def check_c_submitted_sessions_invalid() -> List[str]:
    """Check c: SUBMITTED student or staff sessions that have zero records, or staff sessions containing UNMARKED."""
    offending = []
    # Student sessions submitted with zero records
    student_zero = AttendanceSession.objects.filter(
        status=SessionStatus.SUBMITTED
    ).annotate(
        rec_count=Count('records')
    ).filter(rec_count=0)
    for s in student_zero:
        offending.append(f"student_session:{s.id}")

    # Staff sessions submitted with zero records or unmarked records
    staff_submitted = StaffAttendanceSession.objects.filter(
        status=SessionStatus.SUBMITTED
    ).annotate(
        rec_count=Count('records')
    )
    for s in staff_submitted:
        if s.rec_count == 0 or s.records.filter(status=StaffAttendanceStatus.UNMARKED).exists():
            offending.append(f"staff_session:{s.id}")

    return offending


def check_d_timetable_entry_staff_mismatch() -> List[str]:
    """Check d: Active TimetableEntry rows whose stored staff differs from active SubjectTeacherAssignment or has none."""
    offending = []
    active_entries = TimetableEntry.objects.filter(is_active=True).select_related('section', 'subject', 'staff')
    for entry in active_entries:
        active_assignment = SubjectTeacherAssignment.objects.filter(
            section_id=entry.section_id,
            subject_id=entry.subject_id,
            is_active=True
        ).first()

        if not active_assignment or active_assignment.staff_id != entry.staff_id:
            offending.append(str(entry.id))
    return offending


def check_e_timetable_entry_structure_invalid() -> List[str]:
    """Check e: Active TimetableEntry rows whose period belongs to different shift, weekday is not teaching, or period inactive/not LESSON."""
    offending = []
    teaching_weekdays = set(TeachingDay.objects.filter(is_teaching=True).values_list('weekday', flat=True))
    active_entries = TimetableEntry.objects.filter(is_active=True).select_related('section', 'period')
    for entry in active_entries:
        period = entry.period
        section = entry.section

        is_invalid = False
        if period.shift_id != section.shift_id:
            is_invalid = True
        elif entry.weekday not in teaching_weekdays:
            is_invalid = True
        elif not period.is_active:
            is_invalid = True
        elif period.kind != PeriodKind.LESSON:
            is_invalid = True

        if is_invalid:
            offending.append(str(entry.id))
    return offending


def check_f_teacher_assignments_invalid() -> List[str]:
    """Check f: Active ClassTeacherAssignment or SubjectTeacherAssignment rows whose staff is not ACTIVE, not TEACHING, or does not work section shift."""
    offending = []
    class_assigns = ClassTeacherAssignment.objects.filter(is_active=True).select_related('staff__position', 'section__shift').prefetch_related('staff__shifts')
    for ca in class_assigns:
        staff = ca.staff
        section = ca.section
        category = (staff.position.category.code if hasattr(staff.position.category, 'code') else staff.position.category) if staff.position and staff.position.category else None
        staff_shifts = set(staff.shifts.values_list('id', flat=True))

        if staff.status != StaffStatus.ACTIVE or category != PositionCategory.TEACHING or section.shift_id not in staff_shifts:
            offending.append(f"class_assignment:{ca.id}")

    subj_assigns = SubjectTeacherAssignment.objects.filter(is_active=True).select_related('staff__position', 'section__shift').prefetch_related('staff__shifts')
    for sa in subj_assigns:
        staff = sa.staff
        section = sa.section
        category = (staff.position.category.code if hasattr(staff.position.category, 'code') else staff.position.category) if staff.position and staff.position.category else None
        staff_shifts = set(staff.shifts.values_list('id', flat=True))

        if staff.status != StaffStatus.ACTIVE or category != PositionCategory.TEACHING or section.shift_id not in staff_shifts:
            offending.append(f"subject_assignment:{sa.id}")

    return offending


def check_g_left_staff_active_assignments_or_login() -> List[str]:
    """Check g: Staff with status RESIGNED/TERMINATED that still have active assignments or an active login."""
    offending = []
    left_staff = StaffMember.objects.filter(status__in=[StaffStatus.RESIGNED, StaffStatus.TERMINATED]).select_related('user')
    for staff in left_staff:
        has_active_class = staff.class_teacher_assignments.filter(is_active=True).exists()
        has_active_subj = staff.subject_teacher_assignments.filter(is_active=True).exists()
        has_active_user = bool(staff.user and staff.user.is_active)

        if has_active_class or has_active_subj or has_active_user:
            offending.append(str(staff.id))
    return offending


def check_h_student_sessions_unsupported_enrollment() -> List[str]:
    """Check h: SUBMITTED student sessions with a record whose student has no enrollment covering that date in that section."""
    offending = []
    sessions = AttendanceSession.objects.filter(status=SessionStatus.SUBMITTED).select_related('section')
    for session in sessions:
        records = AttendanceRecord.objects.filter(session_id=session.id)
        for rec in records:
            has_enrollment = Enrollment.objects.filter(
                student_id=rec.student_id,
                section_id=session.section_id,
                start_date__lte=session.date
            ).filter(
                Q(end_date__isnull=True) | Q(end_date__gte=session.date)
            ).exists()

            if not has_enrollment:
                offending.append(f"session:{session.id}/record:{rec.id}")
    return offending


def check_i_closures_overlapping_submitted_sessions() -> List[str]:
    """Check i: SchoolClosure rows that overlap SUBMITTED sessions of the affected shift (student or staff)."""
    offending = []
    closures = SchoolClosure.objects.filter(is_active=True).select_related('shift')
    for closure in closures:
        # Check student sessions
        student_qs = AttendanceSession.objects.filter(
            status=SessionStatus.SUBMITTED,
            date__gte=closure.start_date,
            date__lte=closure.end_date
        )
        if closure.shift_id:
            student_qs = student_qs.filter(section__shift_id=closure.shift_id)

        # Check staff sessions
        staff_qs = StaffAttendanceSession.objects.filter(
            status=SessionStatus.SUBMITTED,
            date__gte=closure.start_date,
            date__lte=closure.end_date
        )
        if closure.shift_id:
            staff_qs = staff_qs.filter(shift_id=closure.shift_id)

        if student_qs.exists() or staff_qs.exists():
            offending.append(str(closure.id))
    return offending


def check_j_active_users_for_left_staff() -> List[str]:
    """Check j: Users linked to a StaffMember that are active while the staff member is RESIGNED/TERMINATED."""
    offending = []
    left_staff_active_users = StaffMember.objects.filter(
        status__in=[StaffStatus.RESIGNED, StaffStatus.TERMINATED],
        user__isnull=False,
        user__is_active=True
    ).select_related('user')
    for sm in left_staff_active_users:
        offending.append(str(sm.user_id))
    return offending


CHECKS = [
    {
        'code': 'check_a',
        'title': 'Student AttendanceSession stored counts equal real counts',
        'func': check_a_student_session_counts,
    },
    {
        'code': 'check_b',
        'title': 'StaffAttendanceSession stored counts equal real counts',
        'func': check_b_staff_session_counts,
    },
    {
        'code': 'check_c',
        'title': 'SUBMITTED sessions with zero records or UNMARKED staff records',
        'func': check_c_submitted_sessions_invalid,
    },
    {
        'code': 'check_d',
        'title': 'Active TimetableEntry staff differs from active SubjectTeacherAssignment',
        'func': check_d_timetable_entry_staff_mismatch,
    },
    {
        'code': 'check_e',
        'title': 'Active TimetableEntry period shift/weekday/status structure invalid',
        'func': check_e_timetable_entry_structure_invalid,
    },
    {
        'code': 'check_f',
        'title': 'Active Class/Subject assignments with inactive/non-teaching/wrong shift staff',
        'func': check_f_teacher_assignments_invalid,
    },
    {
        'code': 'check_g',
        'title': 'Staff with status LEFT having active assignments or active login',
        'func': check_g_left_staff_active_assignments_or_login,
    },
    {
        'code': 'check_h',
        'title': 'SUBMITTED student sessions with records lacking active enrollment',
        'func': check_h_student_sessions_unsupported_enrollment,
    },
    {
        'code': 'check_i',
        'title': 'SchoolClosure rows overlapping SUBMITTED sessions of affected shift',
        'func': check_i_closures_overlapping_submitted_sessions,
    },
    {
        'code': 'check_j',
        'title': 'Active User accounts linked to staff members who have LEFT',
        'func': check_j_active_users_for_left_staff,
    },
]


class Command(BaseCommand):
    help = "Strictly read-only Phase 2 data-integrity verification command."

    def add_arguments(self, parser):
        parser.add_argument(
            '--json',
            action='store_true',
            dest='as_json',
            help='Output integrity results in JSON format.',
        )

    def handle(self, *args, **options):
        as_json = options.get('as_json', False)

        results: Dict[str, Any] = {}
        total_problems = 0

        for chk in CHECKS:
            code = chk['code']
            title = chk['title']
            offending_ids = chk['func']()
            prob_count = len(offending_ids)
            total_problems += prob_count

            results[code] = {
                'title': title,
                'problem_count': prob_count,
                'sample_ids': offending_ids[:10],
            }

        if as_json:
            payload = {
                'total_problems': total_problems,
                'checks': results,
            }
            self.stdout.write(json.dumps(payload, indent=2))
        else:
            self.stdout.write("=" * 90)
            self.stdout.write("PHASE 2 DATA INTEGRITY REPORT (READ-ONLY)")
            self.stdout.write("=" * 90)
            self.stdout.write(f"{'Check':<10} | {'Status':<8} | {'Problems':<10} | {'Description'}")
            self.stdout.write("-" * 90)

            for code, data in results.items():
                status_str = "PASS" if data['problem_count'] == 0 else "FAIL"
                self.stdout.write(
                    f"{code:<10} | {status_str:<8} | {data['problem_count']:<10} | {data['title']}"
                )
                if data['problem_count'] > 0:
                    sample_str = ", ".join(data['sample_ids'])
                    self.stdout.write(f"           --> Sample offending IDs (up to 10): {sample_str}")

            self.stdout.write("=" * 90)
            if total_problems == 0:
                self.stdout.write(self.style.SUCCESS("All integrity checks passed successfully (0 problems)."))
            else:
                self.stdout.write(self.style.ERROR(f"Integrity check failed: {total_problems} total problem(s) detected."))

        if total_problems > 0:
            sys.exit(1)
        else:
            sys.exit(0)
