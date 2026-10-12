import csv
import datetime
from typing import Optional, Dict, Any
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse, JsonResponse, Http404
from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.accounts.models import AuthEvent
from apps.accounts.permissions import RoleCode, user_has_permission, get_user_role_codes
from apps.accounts.services import record_auth_event
from apps.core.clock import get_today
from apps.core.services import record_audit_event
from apps.academics.models import Shift
from apps.staff.models import StaffMember, Position, StaffCategory, StaffStatus
from apps.attendance.models import (
    StaffAttendanceSession,
    StaffAttendanceRecord,
    StaffAttendanceStatus,
    StaffSessionStatus,
    SchoolClosure,
)
from apps.attendance.staff_selectors import (
    staff_day_view,
    staff_school_day_dashboard,
    staff_range_report,
    staff_member_attendance,
    staff_concerns,
    my_attendance,
    expected_staff,
    user_can_view_all_notes,
    user_can_view_staff_notes,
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


class StaffAttendancePermissionMixin:
    """Enforces staff attendance permissions and records AuthEvent on denial."""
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
                details={'path': request.path, 'action': 'staff_attendance_permission_denied'}
            )
            raise PermissionDenied("You do not have permission to access staff attendance.")

        return super().dispatch(request, *args, **kwargs)


class StaffDashboardView(StaffAttendancePermissionMixin, TemplateView):
    """Staff attendance dashboard showing all shifts for a selected date."""
    template_name = 'attendance/staff/dashboard.html'
    required_permission = 'staff_attendance.view_all'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        today = get_today()
        req_date = parse_date_param(self.request.GET.get('date'), default=today)
        shift_id = self.request.GET.get('shift')
        shift_obj = None
        if shift_id and shift_id != 'all':
            shift_obj = Shift.objects.filter(pk=shift_id, is_active=True).first()

        data = staff_school_day_dashboard(date=req_date, shift=shift_obj)
        all_shifts = list(Shift.objects.filter(is_active=True).order_by('name'))

        user_roles = get_user_role_codes(self.request.user)
        can_take = self.request.user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER])

        ctx.update({
            'date': req_date,
            'today': today,
            'selected_shift': shift_obj,
            'all_shifts': all_shifts,
            'dashboard': data,
            'shift_cards': data['shift_cards'],
            'missing_registers': data['missing_registers'],
            'absent_list': data['absent_list'],
            'late_list': data['late_list'],
            'excused_list': data['excused_list'],
            'on_leave_list': data['on_leave_list'],
            'can_take': can_take,
            'can_configure_special_day': user_has_permission(self.request.user, 'staff_attendance.configure_special_day'),
        })
        return ctx


class StaffOpenSpecialDayView(StaffAttendancePermissionMixin, View):
    """Opens a special working day register on a non-teaching day with mandatory reason."""
    required_permission = 'staff_attendance.configure_special_day'

    def post(self, request, *args, **kwargs):
        date_str = request.POST.get('date')
        shift_id = request.POST.get('shift_id')
        reason = request.POST.get('reason', '').strip()

        target_date = parse_date_param(date_str)
        if not target_date:
            messages.error(request, "Invalid date provided for special working day.")
            return redirect('attendance:staff_dashboard')

        shift = get_object_or_404(Shift, id=shift_id, is_active=True)

        if not reason:
            messages.error(request, "A reason is mandatory when opening a special working day.")
            return redirect(f"{reverse('attendance:staff_dashboard')}?date={target_date.isoformat()}")

        try:
            session = open_special_day(
                date=target_date,
                shift=shift,
                reason=reason,
                actor=request.user,
                request=request
            )
            messages.success(request, f"Special working day register opened for {shift.name} on {target_date}.")
            return redirect('attendance:staff_take_attendance', date_str=target_date.isoformat(), shift_id=shift.id)
        except ValidationError as err:
            err_msg = err.messages[0] if hasattr(err, 'messages') else str(err)
            messages.error(request, err_msg)
            return redirect(f"{reverse('attendance:staff_dashboard')}?date={target_date.isoformat()}")


class StaffTakeAttendanceView(StaffAttendancePermissionMixin, View):
    """Take or inspect a daily staff register for a specific date and shift."""
    required_permission = 'staff_attendance.take'
    template_name = 'attendance/staff/take.html'

    def get(self, request, date_str, shift_id):
        target_date = parse_date_param(date_str)
        if not target_date:
            raise Http404("Invalid date")

        shift = get_object_or_404(Shift, id=shift_id, is_active=True)

        # Ensure session exists or open it
        session = StaffAttendanceSession.objects.filter(date=target_date, shift=shift).first()
        if not session:
            try:
                session = open_staff_session(date=target_date, shift=shift, actor=request.user, request=request)
            except ValidationError as err:
                err_msg = err.messages[0] if hasattr(err, 'messages') else str(err)
                messages.error(request, err_msg)
                return redirect(f"{reverse('attendance:staff_dashboard')}?date={target_date.isoformat()}")

        day_data = staff_day_view(session, requesting_user=request.user)
        expected_info = expected_staff(target_date, shift)

        today = get_today()
        ht_window_days = getattr(settings, 'STAFF_ATTENDANCE_HEAD_TEACHER_EDIT_DAYS', 7)
        days_since = (today - target_date).days
        is_within_ht_window = (days_since <= ht_window_days)

        user_roles = get_user_role_codes(request.user)
        is_admin = request.user.is_superuser or RoleCode.ADMIN in user_roles
        is_ht = RoleCode.HEAD_TEACHER in user_roles

        can_correct = is_admin or (is_ht and is_within_ht_window)

        context = {
            'session': session,
            'shift': shift,
            'date': target_date,
            'records': day_data['records'],
            'not_included': expected_info.not_included,
            'is_open': (session.status == StaffSessionStatus.OPEN),
            'is_submitted': (session.status == StaffSessionStatus.SUBMITTED),
            'can_correct': can_correct,
            'is_within_ht_window': is_within_ht_window,
            'ht_window_days': ht_window_days,
            'days_since': days_since,
            'is_admin': is_admin,
            'is_ht': is_ht,
            'status_choices': StaffAttendanceStatus.choices,
        }
        return render(request, self.template_name, context)


class StaffMarkHTMXView(StaffAttendancePermissionMixin, View):
    """HTMX endpoint saving a single staff attendance record tap."""
    required_permission = 'staff_attendance.take'

    def post(self, request, date_str, shift_id, staff_id):
        target_date = parse_date_param(date_str)
        if not target_date:
            return JsonResponse({'error': 'Invalid date'}, status=400)

        shift = get_object_or_404(Shift, id=shift_id)
        session = get_object_or_404(StaffAttendanceSession, date=target_date, shift=shift)
        staff = get_object_or_404(StaffMember, id=staff_id)

        status = request.POST.get('status', '').strip()
        check_in_raw = request.POST.get('check_in_time', '').strip()
        note = request.POST.get('note', '').strip()

        check_in_time = None
        if check_in_raw:
            try:
                parts = check_in_raw.split(':')
                check_in_time = datetime.time(int(parts[0]), int(parts[1]))
            except Exception:
                return JsonResponse({'error': 'Invalid time format (HH:MM required)'}, status=400)

        try:
            record = mark_staff(
                session=session,
                staff=staff,
                status=status,
                check_in_time=check_in_time,
                note=note,
                actor=request.user
            )
        except (ValidationError, PermissionDenied) as err:
            err_msg = err.messages[0] if hasattr(err, 'messages') else str(err)
            return JsonResponse({'error': err_msg}, status=400)

        session.refresh_from_db()
        day_data = staff_day_view(session, requesting_user=request.user)
        rec_item = next((r for r in day_data['records'] if r['staff_id'] == staff.id), None)

        context = {
            'item': rec_item,
            'session': session,
            'shift': shift,
            'date': target_date,
            'is_open': (session.status == StaffSessionStatus.OPEN),
            'status_choices': StaffAttendanceStatus.choices,
        }
        return render(request, 'attendance/staff/_take_row.html', context)


class StaffMarkAllHTMXView(StaffAttendancePermissionMixin, View):
    """HTMX endpoint marking all remaining UNMARKED records as PRESENT."""
    required_permission = 'staff_attendance.take'

    def post(self, request, date_str, shift_id):
        target_date = parse_date_param(date_str)
        shift = get_object_or_404(Shift, id=shift_id)
        session = get_object_or_404(StaffAttendanceSession, date=target_date, shift=shift)

        try:
            count = mark_all_unmarked_present(session, actor=request.user, request=request)
            messages.success(request, f"Marked {count} unmarked staff member(s) as Present.")
        except ValidationError as err:
            err_msg = err.messages[0] if hasattr(err, 'messages') else str(err)
            messages.error(request, err_msg)

        return redirect('attendance:staff_take_attendance', date_str=date_str, shift_id=shift_id)


class StaffRefreshRosterHTMXView(StaffAttendancePermissionMixin, View):
    """HTMX endpoint refreshing roster for an OPEN register."""
    required_permission = 'staff_attendance.take'

    def post(self, request, date_str, shift_id):
        target_date = parse_date_param(date_str)
        shift = get_object_or_404(Shift, id=shift_id)
        session = get_object_or_404(StaffAttendanceSession, date=target_date, shift=shift)

        try:
            res = refresh_staff_roster(session, actor=request.user, request=request)
            added = res['added_count']
            outside = len(res.get('outside_roster', []))
            messages.success(request, f"Roster refreshed: {added} added, {outside} no longer in roster.")
        except ValidationError as err:
            err_msg = err.messages[0] if hasattr(err, 'messages') else str(err)
            messages.error(request, err_msg)

        return redirect('attendance:staff_take_attendance', date_str=date_str, shift_id=shift_id)


class StaffSubmitView(StaffAttendancePermissionMixin, View):
    """Submit a finalized staff register."""
    required_permission = 'staff_attendance.take'

    def post(self, request, date_str, shift_id):
        target_date = parse_date_param(date_str)
        shift = get_object_or_404(Shift, id=shift_id)
        session = get_object_or_404(StaffAttendanceSession, date=target_date, shift=shift)

        try:
            session = submit_staff_session(session, actor=request.user, request=request)
            messages.success(request, f"Staff attendance register for {shift.name} successfully submitted and locked.")
        except ValidationError as err:
            err_msg = err.messages[0] if hasattr(err, 'messages') else str(err)
            messages.error(request, err_msg)

        return redirect('attendance:staff_take_attendance', date_str=date_str, shift_id=shift_id)


class StaffCorrectRecordView(StaffAttendancePermissionMixin, View):
    """Correct a SUBMITTED staff record with reason."""
    required_permission = 'staff_attendance.correct'

    def post(self, request, record_id):
        record = get_object_or_404(StaffAttendanceRecord.objects.select_related('session__shift', 'staff'), id=record_id)
        new_status = request.POST.get('status', '').strip()
        new_note = request.POST.get('note', '').strip()
        reason = request.POST.get('reason', '').strip()
        check_in_raw = request.POST.get('check_in_time', '').strip()

        new_check_in = None
        if check_in_raw:
            try:
                parts = check_in_raw.split(':')
                new_check_in = datetime.time(int(parts[0]), int(parts[1]))
            except Exception:
                messages.error(request, "Invalid check-in time format (HH:MM required).")
                return redirect('attendance:staff_take_attendance', date_str=record.session.date.isoformat(), shift_id=record.session.shift_id)

        try:
            correct_staff_record(
                record=record,
                new_status=new_status,
                new_note=new_note,
                new_check_in_time=new_check_in,
                reason=reason,
                actor=request.user,
                request=request
            )
            messages.success(request, f"Attendance record for {record.staff.full_name} corrected successfully.")
        except (ValidationError, PermissionDenied) as err:
            err_msg = err.messages[0] if hasattr(err, 'messages') else str(err)
            messages.error(request, err_msg)

        return redirect('attendance:staff_take_attendance', date_str=record.session.date.isoformat(), shift_id=record.session.shift_id)


class StaffRangeReportView(StaffAttendancePermissionMixin, TemplateView):
    """Range report summarizing staff attendance counts, rate, and late minutes."""
    template_name = 'attendance/staff/report.html'
    required_permission = 'staff_attendance.view_all'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        today = get_today()
        start = parse_date_param(self.request.GET.get('start'), default=today - datetime.timedelta(days=30))
        end = parse_date_param(self.request.GET.get('end'), default=today)

        category = self.request.GET.get('category', '').strip()
        position = self.request.GET.get('position', '').strip()
        shift = self.request.GET.get('shift', '').strip()
        status = self.request.GET.get('status', '').strip()

        filters = {}
        if category:
            filters['category'] = category
        if position:
            filters['position'] = position
        if shift and shift != 'all':
            filters['shift'] = shift
        if status:
            filters['status'] = status

        report_rows = staff_range_report(start=start, end=end, filters=filters, requesting_user=self.request.user)

        ctx.update({
            'start_date': start,
            'end_date': end,
            'today': today,
            'filters': filters,
            'report_rows': report_rows,
            'categories': list(StaffCategory.objects.filter(is_active=True).values_list('code', 'name')),
            'positions': Position.objects.all().order_by('title'),
            'shifts': Shift.objects.filter(is_active=True).order_by('name'),
            'statuses': StaffStatus.choices,
            'can_export': user_has_permission(self.request.user, 'staff_attendance.export'),
        })
        return ctx


class StaffRangeReportCSVView(StaffAttendancePermissionMixin, View):
    """Export range report to CSV. Safe from CSV injection; strictly no notes."""
    required_permission = 'staff_attendance.export'

    def get(self, request):
        today = get_today()
        start = parse_date_param(request.GET.get('start'), default=today - datetime.timedelta(days=30))
        end = parse_date_param(request.GET.get('end'), default=today)

        filters = {}
        if request.GET.get('category'):
            filters['category'] = request.GET.get('category')
        if request.GET.get('position'):
            filters['position'] = request.GET.get('position')
        if request.GET.get('shift') and request.GET.get('shift') != 'all':
            filters['shift'] = request.GET.get('shift')
        if request.GET.get('status'):
            filters['status'] = request.GET.get('status')

        report_rows = staff_range_report(start=start, end=end, filters=filters, requesting_user=request.user)

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        filename = f"staff_attendance_report_{start}_{end}.csv"
        response['Content-Disposition'] = f'attachment; filename="{filename}"'

        writer = csv.writer(response)
        writer.writerow([
            'Staff Number', 'Full Name', 'Category', 'Position', 'Status',
            'Shift', 'Present', 'Late', 'Absent', 'Excused', 'On Leave',
            'Rate (%)', 'Total Late Minutes', 'Expected Days', 'Submitted Days', 'Days Not Submitted'
        ])

        for r in report_rows:
            rate_str = f"{r['rate']:.1f}%" if r['rate'] is not None else "—"
            writer.writerow([
                sanitize_csv_cell(r['staff_number']),
                sanitize_csv_cell(r['staff_name']),
                sanitize_csv_cell(r['category_display']),
                sanitize_csv_cell(r['position_title']),
                sanitize_csv_cell(r['status_display']),
                sanitize_csv_cell(r['shift_name']),
                r['present_count'],
                r['late_count'],
                r['absent_count'],
                r['excused_count'],
                r['on_leave_count'],
                rate_str,
                r['total_late_minutes'],
                r['expected_days'],
                r['submitted_days'],
                r['days_not_submitted'],
            ])

        record_audit_event(
            request=request,
            event_type='STAFF_ATTENDANCE_REPORT_EXPORTED',
            actor=request.user,
            metadata={'start_date': str(start), 'end_date': str(end), 'rows_count': len(report_rows)}
        )
        return response


class StaffConcernsView(StaffAttendancePermissionMixin, TemplateView):
    """Concerns page showing consecutive absences, low rate, and frequent lateness."""
    template_name = 'attendance/staff/concerns.html'
    required_permission = 'staff_attendance.view_all'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        today = get_today()
        start = parse_date_param(self.request.GET.get('start'), default=today - datetime.timedelta(days=30))
        end = parse_date_param(self.request.GET.get('end'), default=today)

        filters = {}
        if self.request.GET.get('category'):
            filters['category'] = self.request.GET.get('category')
        if self.request.GET.get('position'):
            filters['position'] = self.request.GET.get('position')
        if self.request.GET.get('status'):
            filters['status'] = self.request.GET.get('status')

        concerns_data = staff_concerns(start=start, end=end, filters=filters)

        ctx.update({
            'start_date': start,
            'end_date': end,
            'today': today,
            'filters': filters,
            'concerns': concerns_data,
            'consecutive_absences': concerns_data['consecutive_absences'],
            'low_rate': concerns_data['low_rate'],
            'frequent_lateness': concerns_data['frequent_lateness'],
            'categories': list(StaffCategory.objects.filter(is_active=True).values_list('code', 'name')),
            'positions': Position.objects.all().order_by('title'),
            'statuses': StaffStatus.choices,
            'can_export': user_has_permission(self.request.user, 'staff_attendance.export'),
        })
        return ctx


class StaffConcernsCSVView(StaffAttendancePermissionMixin, View):
    """Export concerns to CSV with 3 sections. Safe from CSV injection; strictly no notes."""
    required_permission = 'staff_attendance.export'

    def get(self, request):
        today = get_today()
        start = parse_date_param(request.GET.get('start'), default=today - datetime.timedelta(days=30))
        end = parse_date_param(request.GET.get('end'), default=today)

        filters = {}
        if request.GET.get('category'):
            filters['category'] = request.GET.get('category')
        if request.GET.get('position'):
            filters['position'] = request.GET.get('position')
        if request.GET.get('status'):
            filters['status'] = request.GET.get('status')

        concerns_data = staff_concerns(start=start, end=end, filters=filters)

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        filename = f"staff_attendance_concerns_{start}_{end}.csv"
        response['Content-Disposition'] = f'attachment; filename="{filename}"'

        writer = csv.writer(response)

        # Section 1: Consecutive Absences
        writer.writerow(['CONSECUTIVE ABSENCES ALERT'])
        writer.writerow(['Staff Number', 'Full Name', 'Position', 'Consecutive Absence Days', 'Last Absence Date', 'Shifts'])
        for ca in concerns_data['consecutive_absences']:
            writer.writerow([
                sanitize_csv_cell(ca['staff_number']),
                sanitize_csv_cell(ca['staff_name']),
                sanitize_csv_cell(ca['position_title']),
                ca['consecutive_count'],
                ca['last_date'],
                ', '.join(ca['shifts']),
            ])

        writer.writerow([])
        # Section 2: Low Attendance Rate
        writer.writerow(['LOW ATTENDANCE RATE ALERT (< 90%)'])
        writer.writerow(['Staff Number', 'Full Name', 'Position', 'Shift', 'Rate (%)', 'Present', 'Late', 'Absent', 'Excused'])
        for lr in concerns_data['low_rate']:
            rate_str = f"{lr['rate']:.1f}%" if lr['rate'] is not None else "—"
            writer.writerow([
                sanitize_csv_cell(lr['staff_number']),
                sanitize_csv_cell(lr['staff_name']),
                sanitize_csv_cell(lr['position_title']),
                sanitize_csv_cell(lr['shift_name']),
                rate_str,
                lr['present_count'],
                lr['late_count'],
                lr['absent_count'],
                lr['excused_count'],
            ])

        writer.writerow([])
        # Section 3: Frequent Lateness
        writer.writerow(['FREQUENT LATENESS ALERT (>= 5 LATE)'])
        writer.writerow(['Staff Number', 'Full Name', 'Position', 'Shift', 'Late Count', 'Total Late Minutes'])
        for fl in concerns_data['frequent_lateness']:
            writer.writerow([
                sanitize_csv_cell(fl['staff_number']),
                sanitize_csv_cell(fl['staff_name']),
                sanitize_csv_cell(fl['position_title']),
                sanitize_csv_cell(fl['shift_name']),
                fl['late_count'],
                fl['total_late_minutes'],
            ])

        record_audit_event(
            request=request,
            event_type='STAFF_ATTENDANCE_CONCERNS_EXPORTED',
            actor=request.user,
            metadata={'start_date': str(start), 'end_date': str(end)}
        )
        return response


class StaffMemberAttendanceView(View):
    """View individual staff member's attendance history (Admin, HT, or self)."""
    template_name = 'attendance/staff/member.html'

    def dispatch(self, request, pk, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        staff = get_object_or_404(StaffMember.objects.select_related('position'), id=pk)
        user = request.user
        user_roles = get_user_role_codes(user)

        is_admin_or_ht = user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER])
        is_self = (getattr(user, 'staff_member_id', None) == staff.id)

        if not is_admin_or_ht and not is_self:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=user,
                details={'path': request.path, 'action': 'staff_member_attendance_denied', 'staff_id': str(pk)}
            )
            raise PermissionDenied("You do not have permission to view this staff member's attendance.")

        self.staff = staff
        self.is_self = is_self
        self.can_view_note = user_can_view_staff_notes(user, staff)
        return super().dispatch(request, pk, *args, **kwargs)

    def get(self, request, pk):
        today = get_today()
        start = parse_date_param(request.GET.get('start'), default=today - datetime.timedelta(days=60))
        end = parse_date_param(request.GET.get('end'), default=today)

        try:
            page = int(request.GET.get('page', 1))
        except (ValueError, TypeError):
            page = 1

        data = staff_member_attendance(
            staff=self.staff,
            start=start,
            end=end,
            requesting_user=request.user,
            page=page,
            per_page=25
        )

        context = {
            'staff': self.staff,
            'summary': data['summary'],
            'records': data['records'],
            'page': data['page'],
            'total_pages': data['total_pages'],
            'start_date': start,
            'end_date': end,
            'today': today,
            'is_self': self.is_self,
            'can_view_note': self.can_view_note,
        }
        return render(request, self.template_name, context)


class StaffAttendanceProfileTabView(View):
    """Lazy HTMX partial rendered inside the Staff Profile tab."""
    template_name = 'attendance/staff/_member_tab.html'

    def dispatch(self, request, pk, *args, **kwargs):
        if not request.user.is_authenticated:
            return HttpResponse('<div class="p-4 text-rose-500">Unauthenticated</div>', status=401)

        staff = get_object_or_404(StaffMember.objects.select_related('position'), id=pk)
        user = request.user
        user_roles = get_user_role_codes(user)

        is_admin_or_ht = user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER])
        is_self = (getattr(user, 'staff_member_id', None) == staff.id)

        if not is_admin_or_ht and not is_self:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=user,
                details={'path': request.path, 'action': 'staff_tab_permission_denied', 'staff_id': str(pk)}
            )
            return HttpResponse('<div class="p-4 text-rose-500">Permission denied</div>', status=403)

        self.staff = staff
        return super().dispatch(request, pk, *args, **kwargs)

    def get(self, request, pk):
        today = get_today()
        start = today - datetime.timedelta(days=30)
        data = staff_member_attendance(
            staff=self.staff,
            start=start,
            end=today,
            requesting_user=request.user,
            page=1,
            per_page=10
        )
        context = {
            'staff': self.staff,
            'summary': data['summary'],
            'records': data['records'],
            'can_view_note': data['can_view_note'],
        }
        return render(request, self.template_name, context)


class MyAttendanceView(View):
    """View logged-in staff member's own attendance (SUBMITTED sessions only)."""
    template_name = 'attendance/staff/my_attendance.html'

    def get(self, request):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        linked_staff = getattr(request.user, 'staff_member', None)
        if not linked_staff:
            return render(request, 'attendance/staff/no_staff_record.html', status=200)

        today = get_today()
        start = parse_date_param(request.GET.get('start'), default=today - datetime.timedelta(days=60))
        end = parse_date_param(request.GET.get('end'), default=today)

        try:
            page = int(request.GET.get('page', 1))
        except (ValueError, TypeError):
            page = 1

        data = my_attendance(request.user, start=start, end=end, page=page, per_page=25)

        context = {
            'staff': data['staff'],
            'summary': data['summary'],
            'records': data['records'],
            'page': data['page'],
            'total_pages': data['total_pages'],
            'start_date': start,
            'end_date': end,
            'today': today,
            'can_view_note': True,
        }
        return render(request, self.template_name, context)
