import csv
import datetime
from typing import Optional
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction, models
from django.http import HttpResponse, JsonResponse, Http404
from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.accounts.models import AuthEvent
from apps.accounts.permissions import RoleCode, user_has_permission, user_has_any_role
from apps.accounts.services import record_auth_event
from apps.core import clock
get_today = lambda: clock.get_today()
from apps.core.services import record_audit_event
from apps.academics.models import AcademicYear, Section, Shift
from apps.staff.models import ClassTeacherAssignment, SubjectTeacherAssignment, StaffMember
from apps.students.models import Student, Enrollment
from apps.attendance.models import (
    AttendanceStatus, SessionStatus, SchoolClosure,
    AttendanceSession, AttendanceRecord
)
from apps.attendance.selectors import (
    validate_attendance_date,
    expected_dates,
    roster_for,
    section_day_view,
    school_day_dashboard,
    teacher_today,
    section_range_summary,
    student_attendance_summary,
    student_attendance,
    concerns
)
from apps.attendance.services import (
    create_closure,
    update_closure,
    deactivate_closure,
    open_session,
    refresh_roster,
    mark_student,
    mark_all,
    submit_session,
    correct_record,
    StaleSaveError
)
from apps.timetable.models import TeachingDay


def sanitize_csv_cell(val):
    """Neutralize formula injection in CSV cells."""
    if val is None:
        return ""
    s = str(val).strip()
    if s and s[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + s
    return s


def parse_date_param(val, default=None):
    """Safely parse YYYY-MM-DD string into a date object."""
    if not val:
        return default
    if isinstance(val, datetime.date):
        return val
    if isinstance(val, datetime.datetime):
        return val.date()
    try:
        return datetime.datetime.strptime(str(val).strip(), '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return default


class AttendancePermissionMixin:
    """Enforces attendance authorization and logs permission denials via AuthEvent."""
    required_permission = None
    required_any_permissions = None

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        user = request.user
        has_perm = False

        if user.is_superuser:
            has_perm = True
        elif self.required_permission and user_has_permission(user, self.required_permission):
            has_perm = True
        elif self.required_any_permissions:
            if any(user_has_permission(user, p) for p in self.required_any_permissions):
                has_perm = True

        if not has_perm:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=user,
                details={'path': request.path, 'action': 'attendance_permission_denied'}
            )
            raise PermissionDenied("You do not have permission to access this attendance resource.")

        return super().dispatch(request, *args, **kwargs)


class DashboardView(AttendancePermissionMixin, TemplateView):
    """Main administrative attendance dashboard showing school-wide register completion."""
    template_name = 'attendance/dashboard.html'
    required_permission = 'attendance.view_all'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        req_date = parse_date_param(self.request.GET.get('date'), default=get_today())
        shift_id = self.request.GET.get('shift')
        shift_obj = None
        if shift_id and shift_id != 'all':
            shift_obj = Shift.objects.filter(pk=shift_id).first()

        data = school_day_dashboard(date=req_date, shift=shift_obj)

        summary = data['summary']
        stats = {
            'expected_registers': summary['expected_sections_count'],
            'submitted_registers': summary['submitted_sections_count'],
            'draft_registers': summary['draft_sections_count'],
            'missing_registers': summary['missing_sections_count'],
            'overall_attendance_rate': summary['school_present_percentage'],
        }

        sections_data = []
        for item in data['sections']:
            sec = item['section']
            sections_data.append({
                'section': sec,
                'class_teacher': item['class_teacher'],
                'status': item['state'],
                'counters': {
                    'present': item['present_count'],
                    'absent': item['absent_count'],
                    'late': item['late_count'],
                    'excused': item['excused_count'],
                    'roster_count': item['roster_count'],
                },
                'rate': item['present_percentage'],
            })

        ctx.update({
            'selected_date': req_date,
            'selected_shift_id': str(shift_obj.id) if shift_obj else '',
            'stats': stats,
            'sections_data': sections_data,
            'missing_sections': data['missing_sections'],
            'all_shifts': Shift.objects.filter(is_active=True).order_by('order', 'name'),
            'can_take_on_behalf': user_has_permission(self.request.user, 'attendance.take_on_behalf'),
            'can_configure': user_has_permission(self.request.user, 'attendance.configure'),
        })
        return ctx


class TeacherTodayView(View):
    """Daily teacher landing page listing assigned class and subject sections."""

    def get(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        user = request.user
        if not (user.is_superuser or user_has_permission(user, 'attendance.take') or user_has_permission(user, 'attendance.view_section') or user_has_permission(user, 'attendance.view_all')):
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=user,
                details={'path': request.path, 'action': 'attendance_permission_denied'}
            )
            raise PermissionDenied("You do not have permission to access the teacher attendance page.")

        req_date = parse_date_param(request.GET.get('date'), default=get_today())
        staff = StaffMember.objects.filter(user=user).first()

        if staff:
            data = teacher_today(staff, date=req_date)
            class_sections = data['class_sections']
            subject_sections = data['subject_sections']
            is_teaching_day = data['is_teaching_day']
        else:
            class_sections = []
            subject_sections = []
            is_teaching_day = TeachingDay.objects.filter(weekday=req_date.weekday(), is_teaching=True).exists()

        closure = SchoolClosure.objects.filter(
            is_active=True,
            start_date__lte=req_date,
            end_date__gte=req_date
        ).first()

        ctx = {
            'selected_date': req_date,
            'class_sections': class_sections,
            'subject_sections': subject_sections,
            'is_teaching_day': is_teaching_day,
            'closure': closure,
            'has_assignments': bool(class_sections or subject_sections),
        }
        return render(request, 'attendance/today.html', ctx)


def get_take_permissions(user, section, target_date):
    """Evaluates permissions for a user taking or viewing attendance for a section on target_date.

    Returns: (can_edit, is_read_only, role_description)
    """
    today = get_today()
    edit_window = getattr(settings, 'ATTENDANCE_TEACHER_EDIT_DAYS', 2)

    # 1. Admin or Head Teacher (attendance.take_on_behalf)
    if user.is_superuser or user_has_permission(user, 'attendance.take_on_behalf'):
        return True, False, "Admin / Head Teacher"

    # 2. Check Class Teacher
    is_class_teacher = ClassTeacherAssignment.objects.filter(
        section=section,
        staff__user=user,
        is_active=True
    ).exists()

    if is_class_teacher:
        days_diff = (today - target_date).days
        if target_date > today:
            return False, True, "Future date (view only)"
        if days_diff > edit_window:
            return False, True, f"Outside edit window ({edit_window} days)"
        is_valid, msg = validate_attendance_date(section, target_date)
        if not is_valid:
            return False, True, msg
        return True, False, "Class Teacher"

    # 3. Check Subject Teacher
    is_subject_teacher = SubjectTeacherAssignment.objects.filter(
        section=section,
        staff__user=user,
        is_active=True
    ).exists()

    if is_subject_teacher:
        return False, True, "Subject Teacher (view only)"

    # 4. Registrar / General Viewer
    if user_has_permission(user, 'attendance.view_all') or user_has_permission(user, 'attendance.view_section'):
        return False, True, "Staff (view only)"

    return False, False, "Unauthorized"


def get_surrounding_teaching_days(section, target_date):
    """Calculates previous and next teaching days for date switcher."""
    prev_date = None
    next_date = None
    teaching_weekdays = set(TeachingDay.objects.filter(is_teaching=True).values_list('weekday', flat=True))
    ay = section.academic_year

    curr = target_date - datetime.timedelta(days=1)
    while curr >= ay.start_date:
        if curr.weekday() in teaching_weekdays:
            is_closed = SchoolClosure.objects.filter(
                is_active=True,
                start_date__lte=curr,
                end_date__gte=curr
            ).filter(models.Q(shift__isnull=True) | models.Q(shift=section.shift)).exists()
            if not is_closed:
                prev_date = curr
                break
        curr -= datetime.timedelta(days=1)

    today = get_today()
    curr = target_date + datetime.timedelta(days=1)
    while curr <= min(ay.end_date, today):
        if curr.weekday() in teaching_weekdays:
            is_closed = SchoolClosure.objects.filter(
                is_active=True,
                start_date__lte=curr,
                end_date__gte=curr
            ).filter(models.Q(shift__isnull=True) | models.Q(shift=section.shift)).exists()
            if not is_closed:
                next_date = curr
                break
        curr += datetime.timedelta(days=1)

    return prev_date, next_date


class TakeAttendanceView(View):
    """Full-page attendance register for a section on a specific date.

    Auto-opens session for authorized takers.
    """

    def get(self, request, section_id, date_str, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        section = get_object_or_404(Section.objects.select_related('grade_level', 'academic_year', 'shift'), pk=section_id)
        target_date = parse_date_param(date_str)
        if not target_date:
            raise Http404("Invalid date format.")

        can_edit, is_read_only, role_desc = get_take_permissions(request.user, section, target_date)
        if not can_edit and not is_read_only:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'path': request.path, 'action': 'attendance_permission_denied'}
            )
            raise PermissionDenied("You do not have permission to view or take attendance for this section.")

        session = AttendanceSession.objects.filter(section=section, date=target_date).first()

        data = section_day_view(section, target_date, requesting_user=request.user)
        prev_date, next_date = get_surrounding_teaching_days(section, target_date)

        is_submitted = (data['session'] and data['session'].status in (SessionStatus.SUBMITTED, SessionStatus.LOCKED))
        can_correct = False
        if is_submitted:
            if request.user.is_superuser or user_has_permission(request.user, 'attendance.take_on_behalf'):
                can_correct = True
            elif can_edit or (ClassTeacherAssignment.objects.filter(section=section, staff__user=request.user, is_active=True).exists() and (get_today() - target_date).days <= getattr(settings, 'ATTENDANCE_TEACHER_EDIT_DAYS', 2)):
                can_correct = True

        ctx = {
            'section': section,
            'target_date': target_date,
            'date_str': date_str,
            'session': data['session'],
            'records': data['records'],
            'counters': data['counts'],
            'attendance_rate': data['counts']['present_percentage'],
            'can_edit': can_edit and not is_submitted,
            'can_correct': can_correct,
            'can_submit': (can_edit and not is_submitted),
            'can_view_notes': True,
            'previous_date': prev_date,
            'next_date': next_date,
            'is_teaching_day': TeachingDay.objects.filter(weekday=target_date.weekday(), is_teaching=True).exists(),
            'closure': data['closure'],
            'active_class_teacher': data['class_teacher'],
            'statuses': AttendanceStatus.choices,
        }
        return render(request, 'attendance/take.html', ctx)


class MarkStudentHTMXView(View):
    """HTMX endpoint to update a single student's attendance status and note."""

    def post(self, request, section_id, date_str, *args, **kwargs):
        if not request.user.is_authenticated:
            return HttpResponse(status=401)

        section = get_object_or_404(Section, pk=section_id)
        target_date = parse_date_param(date_str)
        if not target_date:
            return HttpResponse("Invalid date.", status=400)

        can_edit, _, _ = get_take_permissions(request.user, section, target_date)
        if not can_edit:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'path': request.path, 'action': 'attendance_permission_denied'}
            )
            return HttpResponse("Permission denied.", status=403)

        session = AttendanceSession.objects.filter(section=section, date=target_date).first()
        if not session:
            try:
                session = open_session(section, target_date, request.user)
            except (ValidationError, PermissionDenied) as e:
                msg = e.messages[0] if hasattr(e, 'messages') else str(e)
                return HttpResponse(msg, status=400)
        elif session.status in (SessionStatus.SUBMITTED, SessionStatus.LOCKED):
            return HttpResponse("Session is closed or submitted.", status=400)

        student_id = request.POST.get('student_id')
        status = request.POST.get('status')
        note = request.POST.get('note', '').strip()
        version_str = request.POST.get('version')
        expected_version = int(version_str) if version_str and version_str.isdigit() else None

        student = get_object_or_404(Student, pk=student_id)

        try:
            record = mark_student(session, student, status, note=note, actor=request.user, expected_version=expected_version)
        except StaleSaveError as e:
            return HttpResponse(str(e), status=409)
        except (ValidationError, PermissionDenied) as e:
            msg = e.messages[0] if hasattr(e, 'messages') else str(e)
            return HttpResponse(msg, status=400)

        session.refresh_from_db()
        data = section_day_view(section, target_date, requesting_user=request.user)

        ctx = {
            'record': record,
            'can_edit': True,
            'can_view_notes': True,
            'statuses': AttendanceStatus.choices,
            'section': section,
            'target_date': target_date,
            'session': session,
            'counters': data['counts'],
            'attendance_rate': data['counts']['present_percentage'],
        }
        return render(request, 'attendance/_take_roster_row.html', ctx)


class MarkAllHTMXView(View):
    """HTMX endpoint to mark all students PRESENT or ABSENT."""

    def post(self, request, section_id, date_str, *args, **kwargs):
        if not request.user.is_authenticated:
            return HttpResponse(status=401)

        section = get_object_or_404(Section, pk=section_id)
        target_date = parse_date_param(date_str)
        if not target_date:
            return HttpResponse("Invalid date.", status=400)

        can_edit, _, _ = get_take_permissions(request.user, section, target_date)
        if not can_edit:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'path': request.path, 'action': 'attendance_permission_denied'}
            )
            return HttpResponse("Permission denied.", status=403)

        session = AttendanceSession.objects.filter(section=section, date=target_date).first()
        if not session:
            try:
                session = open_session(section, target_date, request.user)
            except (ValidationError, PermissionDenied) as e:
                msg = e.messages[0] if hasattr(e, 'messages') else str(e)
                return HttpResponse(msg, status=400)
        elif session.status in (SessionStatus.SUBMITTED, SessionStatus.LOCKED):
            return HttpResponse("Session is closed or submitted.", status=400)

        status = request.POST.get('status', AttendanceStatus.PRESENT)
        version_str = request.POST.get('version')
        expected_version = int(version_str) if version_str and version_str.isdigit() else None
        try:
            mark_all(session, status, actor=request.user, expected_version=expected_version)
        except StaleSaveError as e:
            return HttpResponse(str(e), status=409)
        except (ValidationError, PermissionDenied) as e:
            msg = e.messages[0] if hasattr(e, 'messages') else str(e)
            return HttpResponse(msg, status=400)

        session.refresh_from_db()
        data = section_day_view(section, target_date, requesting_user=request.user)

        ctx = {
            'section': section,
            'target_date': target_date,
            'session': session,
            'records': data['records'],
            'counters': data['counts'],
            'attendance_rate': data['counts']['present_percentage'],
            'can_edit': True,
            'can_view_notes': True,
            'statuses': AttendanceStatus.choices,
        }
        return render(request, 'attendance/_take_roster_table.html', ctx)


class RefreshRosterHTMXView(View):
    """HTMX endpoint to refresh session roster with newly enrolled students."""

    def post(self, request, section_id, date_str, *args, **kwargs):
        if not request.user.is_authenticated:
            return HttpResponse(status=401)

        section = get_object_or_404(Section, pk=section_id)
        target_date = parse_date_param(date_str)
        if not target_date:
            return HttpResponse("Invalid date.", status=400)

        can_edit, _, _ = get_take_permissions(request.user, section, target_date)
        if not can_edit:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'path': request.path, 'action': 'attendance_permission_denied'}
            )
            return HttpResponse("Permission denied.", status=403)

        session = AttendanceSession.objects.filter(section=section, date=target_date).first()
        if not session:
            try:
                session = open_session(section, target_date, request.user)
            except (ValidationError, PermissionDenied) as e:
                msg = e.messages[0] if hasattr(e, 'messages') else str(e)
                return HttpResponse(msg, status=400)
        elif session.status in (SessionStatus.SUBMITTED, SessionStatus.LOCKED):
            return HttpResponse("Session is closed or submitted.", status=400)

        version_str = request.POST.get('version')
        expected_version = int(version_str) if version_str and version_str.isdigit() else None
        try:
            refresh_roster(session, actor=request.user, expected_version=expected_version)
        except StaleSaveError as e:
            return HttpResponse(str(e), status=409)
        except (ValidationError, PermissionDenied) as e:
            msg = e.messages[0] if hasattr(e, 'messages') else str(e)
            return HttpResponse(msg, status=400)

        session.refresh_from_db()
        data = section_day_view(section, target_date, requesting_user=request.user)

        ctx = {
            'section': section,
            'target_date': target_date,
            'session': session,
            'records': data['records'],
            'counters': data['counts'],
            'attendance_rate': data['counts']['present_percentage'],
            'can_edit': True,
            'can_view_notes': True,
            'statuses': AttendanceStatus.choices,
        }
        return render(request, 'attendance/_take_roster_table.html', ctx)


class SubmitAttendanceView(View):
    """Submits the attendance session and locks records from direct inline editing."""

    def post(self, request, section_id, date_str, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        section = get_object_or_404(Section, pk=section_id)
        target_date = parse_date_param(date_str)
        if not target_date:
            raise Http404("Invalid date.")

        can_edit, _, _ = get_take_permissions(request.user, section, target_date)
        if not can_edit:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'path': request.path, 'action': 'attendance_permission_denied'}
            )
            raise PermissionDenied("Permission denied.")

        session = AttendanceSession.objects.filter(section=section, date=target_date).first()
        if not session:
            return HttpResponse("Cannot submit an attendance register that has not been started.", status=400)

        version_str = request.POST.get('version')
        expected_version = int(version_str) if version_str and version_str.isdigit() else None
        try:
            submit_session(session, actor=request.user, expected_version=expected_version)
        except StaleSaveError as e:
            return HttpResponse(str(e), status=409)
        except (ValidationError, PermissionDenied) as e:
            msg = e.messages[0] if hasattr(e, 'messages') else str(e)
            return HttpResponse(msg, status=400)

        return redirect('attendance:take', section_id=section.id, date_str=date_str)


class CorrectRecordView(View):
    """Applies a post-submission correction with a mandatory audit reason."""

    def post(self, request, record_id, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        record = get_object_or_404(AttendanceRecord.objects.select_related('session__section', 'student'), pk=record_id)
        session = record.session

        new_status = request.POST.get('status')
        new_note = request.POST.get('note', '').strip()
        reason = request.POST.get('reason', '').strip()

        try:
            correct_record(record, new_status, new_note, reason, request.user)
        except (ValidationError, PermissionDenied) as e:
            msg = e.messages[0] if hasattr(e, 'messages') else str(e)
            return HttpResponse(msg, status=400)

        record.refresh_from_db()
        session.refresh_from_db()

        if request.headers.get('HX-Request'):
            data = section_day_view(session.section, session.date, requesting_user=request.user)
            ctx = {
                'record': record,
                'can_edit': False,
                'can_correct': True,
                'can_view_notes': True,
                'statuses': AttendanceStatus.choices,
                'section': session.section,
                'target_date': session.date,
                'session': session,
                'counters': data['counts'],
                'attendance_rate': data['counts']['present_percentage'],
            }
            return render(request, 'attendance/_take_roster_row.html', ctx)

        return redirect('attendance:take', section_id=session.section_id, date_str=session.date.isoformat())


class SectionReportView(View):
    """Date-range attendance report for a specific section."""

    def get(self, request, section_id, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        section = get_object_or_404(Section.objects.select_related('grade_level', 'academic_year', 'shift'), pk=section_id)
        user = request.user

        is_assigned_teacher = (
            ClassTeacherAssignment.objects.filter(section=section, staff__user=user, is_active=True).exists() or
            SubjectTeacherAssignment.objects.filter(section=section, staff__user=user, is_active=True).exists()
        )
        has_perm = user.is_superuser or user_has_permission(user, 'attendance.view_all') or (
            user_has_permission(user, 'attendance.view_section') and is_assigned_teacher
        )

        if not has_perm:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=user,
                details={'path': request.path, 'action': 'attendance_permission_denied'}
            )
            raise PermissionDenied("You do not have permission to view reports for this section.")

        today = get_today()
        default_start = today - datetime.timedelta(days=30)
        start_date = parse_date_param(request.GET.get('start_date'), default=default_start)
        end_date = parse_date_param(request.GET.get('end_date'), default=today)

        summary = section_range_summary(section, start_date, end_date)

        ctx = {
            'section': section,
            'start_date': start_date,
            'end_date': end_date,
            'student_summaries': summary['students'],
            'total_sessions': summary['submitted_days_count'],
            'expected_dates': summary['expected_dates'],
            'missing_dates': summary['not_submitted_dates'],
            'can_export': user.is_superuser or user_has_permission(user, 'attendance.export'),
        }
        return render(request, 'attendance/section_report.html', ctx)


class SectionReportCSVView(AttendancePermissionMixin, View):
    """Exports section attendance summary to CSV with formula injection sanitization and audit logging."""
    required_permission = 'attendance.export'

    def get(self, request, section_id, *args, **kwargs):
        section = get_object_or_404(Section.objects.select_related('grade_level', 'academic_year'), pk=section_id)
        today = get_today()
        default_start = today - datetime.timedelta(days=30)
        start_date = parse_date_param(request.GET.get('start_date'), default=default_start)
        end_date = parse_date_param(request.GET.get('end_date'), default=today)

        summary = section_range_summary(section, start_date, end_date)

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        filename = f"attendance_{section.grade_level.name}_{section.name}_{start_date}_{end_date}.csv".replace(' ', '_')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'

        writer = csv.writer(response)
        writer.writerow([
            sanitize_csv_cell("Admission Number"),
            sanitize_csv_cell("Student Name"),
            sanitize_csv_cell("Present"),
            sanitize_csv_cell("Absent"),
            sanitize_csv_cell("Late"),
            sanitize_csv_cell("Excused"),
            sanitize_csv_cell("Total Marked"),
            sanitize_csv_cell("Rate (%)")
        ])

        count = 0
        for item in summary['students']:
            rate_str = f"{item['rate']:.1f}%" if item['rate'] is not None else "N/A"
            writer.writerow([
                sanitize_csv_cell(item['student'].admission_number),
                sanitize_csv_cell(item['student'].full_name),
                sanitize_csv_cell(item['present_count']),
                sanitize_csv_cell(item['absent_count']),
                sanitize_csv_cell(item['late_count']),
                sanitize_csv_cell(item['excused_count']),
                sanitize_csv_cell(item['total_sessions']),
                sanitize_csv_cell(rate_str)
            ])
            count += 1

        record_audit_event(
            request=request,
            event_type='attendance.section_exported_csv',
            actor=request.user,
            object_type='Section',
            object_id=str(section.id),
            metadata={'start_date': str(start_date), 'end_date': str(end_date), 'row_count': count}
        )

        return response


class ConcernsView(AttendancePermissionMixin, TemplateView):
    """Lists students flagged for consecutive absences or low attendance rate."""
    template_name = 'attendance/concerns.html'
    required_permission = 'attendance.view_all'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        year_id = self.request.GET.get('academic_year') or None
        shift_id = self.request.GET.get('shift') or None
        grade_id = self.request.GET.get('grade_level') or None
        section_id = self.request.GET.get('section') or None

        data = concerns(
            filters={
                'academic_year': year_id,
                'shift': shift_id,
                'grade': grade_id,
                'section': section_id,
            }
        )

        ctx.update({
            'consecutive_absences': data['consecutive_absence_students'],
            'low_rate': data['low_rate_students'],
            'academic_years': AcademicYear.objects.order_by('-start_date'),
            'shifts': Shift.objects.filter(is_active=True).order_by('order', 'name'),
            'selected_year_id': str(year_id) if year_id else '',
            'selected_shift_id': str(shift_id) if shift_id else '',
            'selected_grade_id': str(grade_id) if grade_id else '',
            'selected_section_id': str(section_id) if section_id else '',
            'can_export': user_has_permission(self.request.user, 'attendance.export'),
        })
        return ctx


class ConcernsCSVView(AttendancePermissionMixin, View):
    """Exports flagged concerns list to CSV with audit logging."""
    required_permission = 'attendance.export'

    def get(self, request, *args, **kwargs):
        year_id = request.GET.get('academic_year') or None
        shift_id = request.GET.get('shift') or None
        grade_id = request.GET.get('grade_level') or None
        section_id = request.GET.get('section') or None

        data = concerns(
            filters={
                'academic_year': year_id,
                'shift': shift_id,
                'grade': grade_id,
                'section': section_id,
            }
        )

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        today = get_today()
        response['Content-Disposition'] = f'attachment; filename="attendance_concerns_{today}.csv"'

        writer = csv.writer(response)
        writer.writerow([
            sanitize_csv_cell("Type"),
            sanitize_csv_cell("Admission Number"),
            sanitize_csv_cell("Student Name"),
            sanitize_csv_cell("Section"),
            sanitize_csv_cell("Consecutive Absences / Rate (%)")
        ])

        count = 0
        for item in data['consecutive_absence_students']:
            writer.writerow([
                sanitize_csv_cell("Consecutive Absences"),
                sanitize_csv_cell(item['student'].admission_number),
                sanitize_csv_cell(item['student'].full_name),
                sanitize_csv_cell(item['section'].name),
                sanitize_csv_cell(f"{item['consecutive_absences']} consecutive days")
            ])
            count += 1

        for item in data['low_rate_students']:
            rate_val = f"{item['rate']:.1f}%" if item['rate'] is not None else "N/A"
            writer.writerow([
                sanitize_csv_cell("Low Attendance Rate"),
                sanitize_csv_cell(item['student'].admission_number),
                sanitize_csv_cell(item['student'].full_name),
                sanitize_csv_cell(item['section'].name),
                sanitize_csv_cell(rate_val)
            ])
            count += 1

        record_audit_event(
            request=request,
            event_type='attendance.concerns_exported_csv',
            actor=request.user,
            object_type='AttendanceSession',
            object_id='',
            metadata={'row_count': count}
        )

        return response


class ClosuresListView(AttendancePermissionMixin, View):
    """Lists scheduled school closures with creation and deactivation controls."""
    required_permission = 'attendance.configure'

    def get(self, request, *args, **kwargs):
        closures = SchoolClosure.objects.select_related('shift').order_by('-start_date')
        shifts = Shift.objects.filter(is_active=True).order_by('order', 'name')
        return render(request, 'attendance/closures.html', {
            'closures': closures,
            'shifts': shifts,
            'today': get_today(),
        })

    def post(self, request, *args, **kwargs):
        start_date = parse_date_param(request.POST.get('start_date'))
        end_date = parse_date_param(request.POST.get('end_date'))
        reason = request.POST.get('reason', '').strip()
        shift_id = request.POST.get('shift') or None

        shift = Shift.objects.filter(pk=shift_id).first() if shift_id else None

        if not start_date or not end_date or not reason:
            closures = SchoolClosure.objects.select_related('shift').order_by('-start_date')
            shifts = Shift.objects.filter(is_active=True).order_by('order', 'name')
            return render(request, 'attendance/closures.html', {
                'closures': closures,
                'shifts': shifts,
                'today': get_today(),
                'error': 'Start date, end date, and reason are required.'
            }, status=400)

        try:
            create_closure(start_date, end_date, reason, shift=shift, actor=request.user)
        except ValidationError as e:
            closures = SchoolClosure.objects.select_related('shift').order_by('-start_date')
            shifts = Shift.objects.filter(is_active=True).order_by('order', 'name')
            msg = e.messages[0] if hasattr(e, 'messages') else str(e)
            return render(request, 'attendance/closures.html', {
                'closures': closures,
                'shifts': shifts,
                'today': get_today(),
                'error': msg
            }, status=400)

        return redirect('attendance:closures')


class ClosureDeactivateView(AttendancePermissionMixin, View):
    """Deactivates a scheduled closure."""
    required_permission = 'attendance.configure'

    def post(self, request, closure_id, *args, **kwargs):
        closure = get_object_or_404(SchoolClosure, pk=closure_id)
        deactivate_closure(closure, actor=request.user)
        return redirect('attendance:closures')


class StudentAttendanceTabView(View):
    """Lazy HTMX tab loaded inside the Student Profile page."""

    def get(self, request, student_id, *args, **kwargs):
        if not request.user.is_authenticated:
            return HttpResponse(status=401)

        student = get_object_or_404(Student, pk=student_id)
        user = request.user

        has_perm = False
        if user.is_superuser or user_has_permission(user, 'attendance.view_all'):
            has_perm = True
        elif RoleCode.PARENT in user.roles.values_list('code', flat=True):
            has_perm = student.student_guardians.filter(guardian__user=user).exists()
        elif RoleCode.TEACHER in user.roles.values_list('code', flat=True):
            from apps.staff.selectors import get_assigned_section_ids_for_teacher
            teacher_sec_ids = get_assigned_section_ids_for_teacher(user)
            from apps.students.models import EnrollmentStatus
            has_perm = Enrollment.objects.filter(
                student=student,
                section_id__in=teacher_sec_ids,
                status=EnrollmentStatus.ENROLLED
            ).exists()

        if not has_perm:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=user,
                details={'path': request.path, 'action': 'student_tab_attendance_denied'}
            )
            return HttpResponse("Permission denied.", status=403)

        start_date = parse_date_param(request.GET.get('start_date'))
        end_date = parse_date_param(request.GET.get('end_date'))

        data = student_attendance(student, start=start_date, end=end_date, requesting_user=user)

        ctx = {
            'student': student,
            'records': data['days'],
            'counters': data['summary'],
            'attendance_rate': data['summary']['rate'],
            'start_date': start_date,
            'end_date': end_date,
        }
        return render(request, 'attendance/_student_tab.html', ctx)
