import csv
from datetime import datetime, date, time
from django.shortcuts import render, redirect, get_object_or_404
from django.views import View
from django.views.generic import TemplateView
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse, JsonResponse
from django.contrib import messages
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_protect
from django.utils.decorators import method_decorator

from apps.accounts.permissions import RoleCode, PermissionCode, user_has_permission, user_has_any_role
from apps.accounts.services import record_auth_event
from apps.accounts.models import AuthEvent
from apps.core.services import record_audit_event
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject, GradeLevelSubject
from apps.staff.models import StaffMember, StaffStatus, PositionCategory, ClassTeacherAssignment, SubjectTeacherAssignment
from apps.staff.selectors import get_staff_member_by_user
from apps.timetable.models import TeachingDay, Period, PeriodKind, SubjectWeeklyLoad, TimetableEntry
from apps.timetable.services import (
    update_teaching_days, create_period, update_period, deactivate_period,
    generate_period_template, set_subject_weekly_load, clear_subject_weekly_load,
    bulk_set_grade_weekly_loads, place_entry, move_entry, remove_entry,
    clear_section_timetable, copy_timetable_from_previous_year
)
from apps.timetable.selectors import (
    get_setup_checklist, get_section_grid, get_teacher_timetable,
    get_teacher_today_schedule, get_section_completeness,
    get_teacher_weekly_load, get_entries_needing_attention
)


def sanitize_csv_value(val) -> str:
    """Neutralizes formula injection in CSV cells."""
    if val is None:
        return ""
    s = str(val).strip()
    if s and s[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + s
    return s


class TimetableBasePermissionMixin:
    """
    Enforces timetable authorization and logs permission denials via AuthEvent.
    """
    required_permission = None

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        user = request.user
        has_perm = False

        if user.is_superuser:
            has_perm = True
        elif self.required_permission and user_has_permission(user, self.required_permission):
            has_perm = True

        if not has_perm:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=user,
                details={'path': request.path, 'action': 'timetable_permission_denied'}
            )
            raise PermissionDenied("You do not have permission to access this timetable resource.")

        return super().dispatch(request, *args, **kwargs)


class TimetableHomeView(TimetableBasePermissionMixin, TemplateView):
    """
    Timetable Dashboard / Home:
    Setup checklist onboarding with live status, and quick cards.
    """
    required_permission = 'timetable.view'
    template_name = 'timetable/home.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        current_year = AcademicYear.objects.filter(is_current=True).first()
        checklist = get_setup_checklist(current_year)
        attention_entries = get_entries_needing_attention(current_year)

        ctx.update({
            'current_year': current_year,
            'checklist': checklist,
            'attention_count': len(attention_entries),
            'attention_entries': attention_entries[:5],
        })
        return ctx


class TeachingDaysSetupView(TimetableBasePermissionMixin, View):
    """Setup page for configuring teaching weekdays."""
    required_permission = 'timetable.configure'
    template_name = 'timetable/setup_teaching_days.html'

    def get(self, request):
        days = TeachingDay.objects.all().order_by('weekday')
        if not days.exists():
            for w in range(7):
                TeachingDay.objects.create(weekday=w, order=w, is_teaching=False)
            days = TeachingDay.objects.all().order_by('weekday')

        return render(request, self.template_name, {'days': days})

    @method_decorator(csrf_protect)
    def post(self, request):
        selected_days = request.POST.getlist('teaching_days')
        int_days = [int(d) for d in selected_days if d.isdigit()]

        try:
            update_teaching_days(int_days, actor=request.user, request=request)
            messages.success(request, f"Teaching days successfully updated ({len(int_days)} days active).")
        except ValidationError as e:
            messages.error(request, e.message if hasattr(e, 'message') else str(e))

        return redirect('timetable:teaching_days')


class PeriodsSetupView(TimetableBasePermissionMixin, View):
    """Setup page for viewing, creating, updating, and deactivating shift periods."""
    required_permission = 'timetable.configure'
    template_name = 'timetable/setup_periods.html'

    def get(self, request):
        active_shifts = Shift.objects.filter(is_active=True).order_by('order')
        selected_shift_id = request.GET.get('shift')
        current_shift = None

        if selected_shift_id:
            current_shift = active_shifts.filter(pk=selected_shift_id).first()
        if not current_shift:
            current_shift = active_shifts.first()

        periods = []
        if current_shift:
            periods = Period.objects.filter(shift=current_shift, is_active=True).order_by('order')

        return render(request, self.template_name, {
            'shifts': active_shifts,
            'current_shift': current_shift,
            'periods': periods,
            'period_kinds': PeriodKind.choices,
        })

    @method_decorator(csrf_protect)
    def post(self, request):
        action = request.POST.get('action')
        shift_id = request.POST.get('shift_id')
        shift = get_object_or_404(Shift, pk=shift_id)

        try:
            if action == 'create':
                name = request.POST.get('name', '').strip()
                order = int(request.POST.get('order', 1))
                start_str = request.POST.get('start_time', '')
                end_str = request.POST.get('end_time', '')
                kind = request.POST.get('kind', PeriodKind.LESSON)

                start_time = datetime.strptime(start_str, "%H:%M").time()
                end_time = datetime.strptime(end_str, "%H:%M").time()

                create_period(
                    shift=shift,
                    name=name,
                    order=order,
                    start_time=start_time,
                    end_time=end_time,
                    kind=kind,
                    actor=request.user,
                    request=request
                )
                messages.success(request, f"Period '{name}' created successfully.")

            elif action == 'update':
                period_id = request.POST.get('period_id')
                period = get_object_or_404(Period, pk=period_id)
                name = request.POST.get('name', '').strip()
                order = int(request.POST.get('order', 1))
                start_str = request.POST.get('start_time', '')
                end_str = request.POST.get('end_time', '')
                kind = request.POST.get('kind', PeriodKind.LESSON)

                start_time = datetime.strptime(start_str, "%H:%M").time() if start_str else None
                end_time = datetime.strptime(end_str, "%H:%M").time() if end_str else None

                update_period(
                    period=period,
                    name=name,
                    order=order,
                    start_time=start_time,
                    end_time=end_time,
                    kind=kind,
                    actor=request.user,
                    request=request
                )
                messages.success(request, f"Period '{period.name}' updated successfully.")

            elif action == 'deactivate':
                period_id = request.POST.get('period_id')
                period = get_object_or_404(Period, pk=period_id)
                deactivate_period(period=period, actor=request.user, request=request)
                messages.success(request, f"Period '{period.name}' deactivated successfully.")

        except (ValidationError, ValueError) as e:
            messages.error(request, e.message if hasattr(e, 'message') else str(e))

        return redirect(f"{reverse('timetable:periods')}?shift={shift.id}")


class PeriodGeneratorView(TimetableBasePermissionMixin, View):
    """Generates a period template for a shift with preview and confirmation."""
    required_permission = 'timetable.configure'
    template_name = 'timetable/setup_period_generator.html'

    def get(self, request):
        shifts = Shift.objects.filter(is_active=True).order_by('order')
        shift_id = request.GET.get('shift')
        shift = None
        if shift_id:
            shift = shifts.filter(pk=shift_id).first()
        if not shift:
            shift = shifts.first()

        has_periods = Period.objects.filter(shift=shift, is_active=True).exists() if shift else False
        return render(request, self.template_name, {
            'shifts': shifts,
            'shift': shift,
            'current_shift': shift,
            'has_periods': has_periods,
        })

    @method_decorator(csrf_protect)
    def post(self, request):
        shift_id = request.POST.get('shift_id')
        shift = get_object_or_404(Shift, pk=shift_id)
        confirm = request.POST.get('confirm') == 'true'

        try:
            lesson_minutes = int(request.POST.get('lesson_minutes', 45))
            start_str = request.POST.get('first_lesson_start', '')
            first_lesson_start = datetime.strptime(start_str, "%H:%M").time()

            # Optional break configuration
            break_after = request.POST.get('break_after_lesson')
            break_mins = request.POST.get('break_minutes')
            break_name = request.POST.get('break_name', 'Break')
            breaks = []
            if break_after and break_mins:
                breaks.append({
                    'after_lesson': int(break_after),
                    'duration_minutes': int(break_mins),
                    'name': break_name.strip() or 'Break'
                })

            result = generate_period_template(
                shift=shift,
                lesson_minutes=lesson_minutes,
                first_lesson_start=first_lesson_start,
                breaks=breaks,
                confirm=confirm,
                actor=request.user,
                request=request
            )

            if confirm:
                messages.success(request, f"Template successfully generated! {len(result)} periods created for {shift.name}.")
                return redirect(f"{reverse('timetable:periods')}?shift={shift.id}")
            else:
                return render(request, self.template_name, {
                    'shift': shift,
                    'preview_periods': result,
                    'lesson_minutes': lesson_minutes,
                    'first_lesson_start': start_str,
                    'break_after_lesson': break_after,
                    'break_minutes': break_mins,
                    'break_name': break_name,
                    'is_preview': True,
                })

        except (ValidationError, ValueError) as e:
            messages.error(request, e.message if hasattr(e, 'message') else str(e))
            return redirect(f"{reverse('timetable:period_generator')}?shift={shift.id}")


class WeeklyLoadsSetupView(TimetableBasePermissionMixin, View):
    """Setup page for subject weekly loads grid per grade level."""
    required_permission = 'timetable.configure'
    template_name = 'timetable/setup_weekly_loads.html'

    def get(self, request):
        grades = GradeLevel.objects.all().order_by('order')
        selected_grade_id = request.GET.get('grade')
        current_grade = None

        if selected_grade_id:
            current_grade = grades.filter(pk=selected_grade_id).first()
        if not current_grade:
            current_grade = grades.first()

        subjects_data = []
        if current_grade:
            gl_subjects = GradeLevelSubject.objects.filter(grade_level=current_grade).select_related('subject')
            loads_map = {
                l.subject_id: l.periods_per_week
                for l in SubjectWeeklyLoad.objects.filter(grade_level=current_grade, is_active=True)
            }
            for gls in gl_subjects:
                subjects_data.append({
                    'subject': gls.subject,
                    'periods_per_week': loads_map.get(gls.subject_id, ''),
                })

        return render(request, self.template_name, {
            'grades': grades,
            'current_grade': current_grade,
            'subjects_data': subjects_data,
        })

    @method_decorator(csrf_protect)
    def post(self, request):
        grade_id = request.POST.get('grade_id')
        grade = get_object_or_404(GradeLevel, pk=grade_id)

        loads_map = {}
        for key, val in request.POST.items():
            if key.startswith('load_'):
                subj_id = key.replace('load_', '')
                loads_map[subj_id] = int(val) if val.strip().isdigit() else None

        try:
            res = bulk_set_grade_weekly_loads(grade_level=grade, loads_map=loads_map, actor=request.user, request=request)
            messages.success(request, f"Weekly loads updated: {res['updated']} saved, {res['cleared']} cleared.")
        except ValidationError as e:
            messages.error(request, e.message if hasattr(e, 'message') else str(e))

        return redirect(f"{reverse('timetable:weekly_loads')}?grade={grade.id}")


class SectionListView(View):
    """
    Section picker: lists sections grouped by grade & shift with completeness badges.
    Admin & Head Teacher see all sections; Teacher sees only assigned sections.
    """
    template_name = 'timetable/section_list.html'

    def get(self, request):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        user = request.user
        is_admin_or_head = user.is_superuser or user_has_permission(user, 'timetable.view')
        is_teacher = user_has_permission(user, 'timetable.view_own')

        if not is_admin_or_head and not is_teacher:
            record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=user, details={'path': request.path})
            raise PermissionDenied("You do not have permission to view timetable sections.")

        academic_years = AcademicYear.objects.all().order_by('-start_date')
        selected_year_id = request.GET.get('year')
        current_year = None
        if selected_year_id:
            current_year = academic_years.filter(pk=selected_year_id).first()
        if not current_year:
            current_year = academic_years.filter(is_current=True).first() or academic_years.first()

        sections_qs = Section.objects.filter(academic_year=current_year, is_active=True).select_related('grade_level', 'shift')

        # Teacher scoping
        if not is_admin_or_head and is_teacher:
            staff = get_staff_member_by_user(user)
            if not staff:
                record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=user, details={'path': request.path})
                raise PermissionDenied("No staff record linked to your user account.")

            assigned_section_ids = set(
                ClassTeacherAssignment.objects.filter(staff=staff, is_active=True).values_list('section_id', flat=True)
            ).union(
                SubjectTeacherAssignment.objects.filter(staff=staff, is_active=True).values_list('section_id', flat=True)
            )
            sections_qs = sections_qs.filter(id__in=assigned_section_ids)

        # Build list with completeness summary
        sections_with_data = []
        for sec in sections_qs:
            completeness = get_section_completeness(sec)
            sections_with_data.append({
                'section': sec,
                'completeness': completeness,
            })

        return render(request, self.template_name, {
            'academic_years': academic_years,
            'current_year': current_year,
            'sections_with_data': sections_with_data,
            'is_admin_or_head': is_admin_or_head,
        })


class SectionDetailView(View):
    """
    Section timetable view & editor:
    Admin/Head Teacher: full interactive editor.
    Teacher: read-only timetable if assigned to that section.
    Others: 403.
    """
    template_name = 'timetable/section_detail.html'

    def get(self, request, pk):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        section = get_object_or_404(Section.objects.select_related('grade_level', 'academic_year', 'shift'), pk=pk)
        user = request.user
        is_editor = user.is_superuser or user_has_permission(user, 'timetable.manage')
        is_viewer = user_has_permission(user, 'timetable.view_own')

        if not is_editor:
            if not is_viewer:
                record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=user, details={'path': request.path})
                raise PermissionDenied("You do not have permission to view this section timetable.")

            # Validate teacher is assigned to this section (class teacher or subject teacher)
            staff = get_staff_member_by_user(user)
            if not staff:
                record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=user, details={'path': request.path})
                raise PermissionDenied("No staff record linked to your user account.")

            assigned = (
                ClassTeacherAssignment.objects.filter(section=section, staff=staff, is_active=True).exists() or
                SubjectTeacherAssignment.objects.filter(section=section, staff=staff, is_active=True).exists()
            )
            if not assigned:
                record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=user, details={'path': request.path})
                raise PermissionDenied("You can only view timetables of sections you are assigned to teach.")

        grid_data = get_section_grid(section)
        completeness = get_section_completeness(section)

        # Previous academic year for copy feature
        prev_years = AcademicYear.objects.filter(start_date__lt=section.academic_year.start_date).order_by('-start_date')

        return render(request, self.template_name, {
            'section': section,
            'grid_data': grid_data,
            'completeness': completeness,
            'is_editor': is_editor,
            'prev_years': prev_years,
        })


class SectionPrintView(View):
    """Printable read-only view of a section timetable."""
    template_name = 'timetable/section_print.html'

    def get(self, request, pk):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        section = get_object_or_404(Section.objects.select_related('grade_level', 'academic_year', 'shift'), pk=pk)
        user = request.user
        is_editor = user.is_superuser or user_has_permission(user, 'timetable.manage')

        if not is_editor:
            staff = get_staff_member_by_user(user)
            assigned = staff and (
                ClassTeacherAssignment.objects.filter(section=section, staff=staff, is_active=True).exists() or
                SubjectTeacherAssignment.objects.filter(section=section, staff=staff, is_active=True).exists()
            )
            if not assigned:
                record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=user, details={'path': request.path})
                raise PermissionDenied("You do not have permission to print this section timetable.")

        grid_data = get_section_grid(section)
        return render(request, self.template_name, {
            'section': section,
            'grid_data': grid_data,
        })


class SectionCellModalView(View):
    """
    HTMX endpoint returning modal fragment for placing a subject in an empty cell.
    Evaluates assigned teacher availability and clashing reasons.
    """
    def get(self, request, pk, weekday, period_id):
        if not (request.user.is_superuser or user_has_permission(request.user, 'timetable.manage')):
            record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=request.user, details={'path': request.path})
            raise PermissionDenied("You do not have permission to place timetable entries.")

        section = get_object_or_404(Section.objects.select_related('grade_level', 'academic_year', 'shift'), pk=pk)
        period = get_object_or_404(Period, pk=period_id, shift=section.shift, is_active=True)

        gl_subjects = GradeLevelSubject.objects.filter(grade_level=section.grade_level).select_related('subject')
        assignments = {
            a.subject_id: a
            for a in SubjectTeacherAssignment.objects.filter(section=section, is_active=True).select_related('staff')
        }

        # Check teacher availability for each subject
        subject_options = []
        for gls in gl_subjects:
            subj = gls.subject
            asgn = assignments.get(subj.id)
            if not asgn:
                subject_options.append({
                    'subject': subj,
                    'teacher': None,
                    'can_place': False,
                    'disabled_reason': "No teacher assigned (assign in Subject Assignments screen)",
                })
                continue

            teacher = asgn.staff
            if teacher.status in (StaffStatus.RESIGNED, StaffStatus.TERMINATED):
                subject_options.append({
                    'subject': subj,
                    'teacher': teacher,
                    'can_place': False,
                    'disabled_reason': f"Teacher {teacher.full_name} has left the school",
                })
                continue

            # Check clashing timetable entries
            clashes = TimetableEntry.objects.filter(
                staff=teacher,
                academic_year=section.academic_year,
                weekday=weekday,
                is_active=True,
                start_time__lt=period.end_time,
                end_time__gt=period.start_time
            ).select_related('section', 'subject')

            if clashes.exists():
                clash = clashes.first()
                subject_options.append({
                    'subject': subj,
                    'teacher': teacher,
                    'can_place': False,
                    'disabled_reason': f"Busy teaching {clash.subject.name} in section {clash.section.name} ({clash.start_time.strftime('%H:%M')}-{clash.end_time.strftime('%H:%M')})",
                })
            else:
                warning_note = None
                if teacher.status in (StaffStatus.ON_LEAVE, StaffStatus.SUSPENDED):
                    warning_note = f"Warning: {teacher.full_name} is currently {teacher.get_status_display()}."
                subject_options.append({
                    'subject': subj,
                    'teacher': teacher,
                    'can_place': True,
                    'warning_note': warning_note,
                })

        return render(request, 'timetable/partials/place_modal.html', {
            'section': section,
            'weekday': weekday,
            'weekday_name': TeachingDay.WEEKDAY_NAMES.get(weekday, str(weekday)),
            'period': period,
            'subject_options': subject_options,
        })


class SectionPlaceEntryView(View):
    """POST endpoint to place an entry into a cell."""
    @method_decorator(csrf_protect)
    def post(self, request, pk):
        if not (request.user.is_superuser or user_has_permission(request.user, 'timetable.manage')):
            record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=request.user, details={'path': request.path})
            raise PermissionDenied("You do not have permission to place entries.")

        section = get_object_or_404(Section, pk=pk)
        weekday = int(request.POST.get('weekday'))
        period_id = request.POST.get('period_id')
        subject_id = request.POST.get('subject_id')

        period = get_object_or_404(Period, pk=period_id)
        subject = get_object_or_404(Subject, pk=subject_id)

        try:
            entry, warnings = place_entry(
                section=section,
                weekday=weekday,
                period=period,
                subject=subject,
                actor=request.user,
                request=request
            )
            for w in warnings:
                messages.warning(request, w)
            messages.success(request, f"Placed {subject.name} on {TeachingDay.WEEKDAY_NAMES.get(weekday)} {period.name}.")
        except ValidationError as e:
            messages.error(request, e.message if hasattr(e, 'message') else str(e))

        return redirect('timetable:section_detail', pk=section.id)


class SectionMoveEntryView(View):
    """POST endpoint to move an entry."""
    @method_decorator(csrf_protect)
    def post(self, request, pk):
        if not (request.user.is_superuser or user_has_permission(request.user, 'timetable.manage')):
            record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=request.user, details={'path': request.path})
            raise PermissionDenied("You do not have permission to move entries.")

        section = get_object_or_404(Section, pk=pk)
        entry_id = request.POST.get('entry_id')
        new_weekday = int(request.POST.get('new_weekday'))
        new_period_id = request.POST.get('new_period_id')

        entry = get_object_or_404(TimetableEntry, pk=entry_id, section=section)
        new_period = get_object_or_404(Period, pk=new_period_id)

        try:
            moved, warnings = move_entry(
                entry=entry,
                new_weekday=new_weekday,
                new_period=new_period,
                actor=request.user,
                request=request
            )
            for w in warnings:
                messages.warning(request, w)
            messages.success(request, f"Moved to {TeachingDay.WEEKDAY_NAMES.get(new_weekday)} {new_period.name}.")
        except ValidationError as e:
            messages.error(request, e.message if hasattr(e, 'message') else str(e))

        return redirect('timetable:section_detail', pk=section.id)


class SectionRemoveEntryView(View):
    """POST endpoint to soft-delete an entry."""
    @method_decorator(csrf_protect)
    def post(self, request, pk):
        if not (request.user.is_superuser or user_has_permission(request.user, 'timetable.manage')):
            record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=request.user, details={'path': request.path})
            raise PermissionDenied("You do not have permission to remove entries.")

        section = get_object_or_404(Section, pk=pk)
        entry_id = request.POST.get('entry_id')
        entry = get_object_or_404(TimetableEntry, pk=entry_id, section=section)

        remove_entry(entry, actor=request.user, request=request)
        messages.success(request, f"Removed {entry.subject.name} from {TeachingDay.WEEKDAY_NAMES.get(entry.weekday)} {entry.period.name}.")
        return redirect('timetable:section_detail', pk=section.id)


class SectionClearTimetableView(View):
    """POST endpoint to clear all active entries of a section."""
    @method_decorator(csrf_protect)
    def post(self, request, pk):
        if not (request.user.is_superuser or user_has_permission(request.user, 'timetable.manage')):
            record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=request.user, details={'path': request.path})
            raise PermissionDenied("You do not have permission to clear section timetables.")

        section = get_object_or_404(Section, pk=pk)
        cleared_count = clear_section_timetable(section, actor=request.user, request=request)
        messages.success(request, f"Cleared {cleared_count} timetable entries for section {section.name}.")
        return redirect('timetable:section_detail', pk=section.id)


class SectionCopyTimetableView(View):
    """Two-phase copy timetable from previous year (preview then confirm)."""
    @method_decorator(csrf_protect)
    def post(self, request, pk):
        if not (request.user.is_superuser or user_has_permission(request.user, 'timetable.manage')):
            record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=request.user, details={'path': request.path})
            raise PermissionDenied("You do not have permission to copy timetables.")

        target_section = get_object_or_404(Section, pk=pk)
        source_year_id = request.POST.get('source_year_id')
        source_year = get_object_or_404(AcademicYear, pk=source_year_id)
        confirm = request.POST.get('confirm') == 'true'

        result = copy_timetable_from_previous_year(
            source_year=source_year,
            target_year=target_section.academic_year,
            actor=request.user,
            confirm=confirm,
            request=request
        )

        if confirm:
            messages.success(request, f"Successfully copied {result['can_copy_count']} entries from {source_year.name}.")
            return redirect('timetable:section_detail', pk=target_section.id)
        else:
            return render(request, 'timetable/partials/copy_preview_modal.html', {
                'section': target_section,
                'source_year': source_year,
                'result': result,
            })


class SectionExportCsvView(View):
    """Exports section timetable to CSV for Admin and Head Teacher. Injection-safe, audited."""
    def get(self, request, pk):
        if not (request.user.is_superuser or user_has_permission(request.user, 'timetable.manage')):
            record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=request.user, details={'path': request.path})
            raise PermissionDenied("You do not have permission to export timetables.")

        section = get_object_or_404(Section.objects.select_related('grade_level', 'academic_year', 'shift'), pk=pk)
        grid_data = get_section_grid(section)

        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="timetable_section_{section.name}_{timezone.now().strftime("%Y%m%d_%H%M%S")}.csv"'
        response['X-Content-Type-Options'] = 'nosniff'

        writer = csv.writer(response)
        # Header row: Period, Time, [Teaching Days]
        header = ['Period', 'Start Time', 'End Time', 'Kind'] + [td.name for td in grid_data['teaching_days']]
        writer.writerow(header)

        count = 0
        for row in grid_data['grid_rows']:
            period = row['period']
            row_cells = [
                sanitize_csv_value(period.name),
                sanitize_csv_value(period.start_time.strftime('%H:%M')),
                sanitize_csv_value(period.end_time.strftime('%H:%M')),
                sanitize_csv_value(period.get_kind_display()),
            ]
            for td in grid_data['teaching_days']:
                entry = row['cells'].get(td.weekday)
                if entry:
                    cell_text = f"{entry.subject.name} ({entry.staff.full_name})"
                    count += 1
                else:
                    cell_text = "BREAK" if period.kind == PeriodKind.BREAK else "-"
                row_cells.append(sanitize_csv_value(cell_text))
            writer.writerow(row_cells)

        record_audit_event(
            request=request,
            actor=request.user,
            event_type="timetable.section_exported_csv",
            object_type="Section",
            object_id=str(section.pk),
            metadata={'section_name': section.name, 'entries_count': count}
        )

        return response


class TeacherDetailView(View):
    """
    Teacher timetable view:
    Admin/Head Teacher: can view any teacher.
    Teacher: can view ONLY their own timetable (IDOR protection).
    """
    template_name = 'timetable/teacher_detail.html'

    def get(self, request, pk):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        target_staff = get_object_or_404(StaffMember.objects.select_related('position'), pk=pk)
        user = request.user
        is_admin_or_head = user.is_superuser or user_has_permission(user, 'timetable.view')

        if not is_admin_or_head:
            if not user_has_permission(user, 'timetable.view_own'):
                record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=user, details={'path': request.path})
                raise PermissionDenied("You do not have permission to view teacher timetables.")

            # IDOR check: teachers can only view their own
            user_staff = get_staff_member_by_user(user)
            if not user_staff or user_staff.id != target_staff.id:
                record_auth_event(
                    request,
                    AuthEvent.EVENT_PERMISSION_DENIED,
                    user=user,
                    details={'path': request.path, 'action': 'teacher_timetable_idor_blocked'}
                )
                raise PermissionDenied("You can only view your own timetable.")

        current_year = AcademicYear.objects.filter(is_current=True).first()
        tt_data = get_teacher_timetable(target_staff, current_year)
        today_data = get_teacher_today_schedule(target_staff)

        return render(request, self.template_name, {
            'target_staff': target_staff,
            'current_year': current_year,
            'tt_data': tt_data,
            'today_data': today_data,
            'is_admin_or_head': is_admin_or_head,
        })


class TeacherMyTimetableView(View):
    """My timetable view for teachers with linked staff records."""
    template_name = 'timetable/teacher_my_timetable.html'

    def get(self, request):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        user = request.user
        if not user_has_permission(user, 'timetable.view_own'):
            record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=user, details={'path': request.path})
            raise PermissionDenied("You do not have permission to view your timetable.")

        staff = get_staff_member_by_user(user)
        if not staff or staff.status != StaffStatus.ACTIVE:
            record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=user, details={'path': request.path})
            raise PermissionDenied("Active staff member record required to view timetable.")

        current_year = AcademicYear.objects.filter(is_current=True).first()
        tt_data = get_teacher_timetable(staff, current_year)
        today_data = get_teacher_today_schedule(staff)

        return render(request, self.template_name, {
            'staff': staff,
            'current_year': current_year,
            'tt_data': tt_data,
            'today_data': today_data,
        })


class TeacherExportCsvView(View):
    """Exports teacher timetable to CSV for Admin and Head Teacher. Injection-safe, audited."""
    def get(self, request, pk):
        if not (request.user.is_superuser or user_has_permission(request.user, 'timetable.manage')):
            record_auth_event(request, AuthEvent.EVENT_PERMISSION_DENIED, user=request.user, details={'path': request.path})
            raise PermissionDenied("You do not have permission to export teacher timetables.")

        staff = get_object_or_404(StaffMember, pk=pk)
        current_year = AcademicYear.objects.filter(is_current=True).first()
        tt_data = get_teacher_timetable(staff, current_year)

        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="timetable_teacher_{staff.staff_number}_{timezone.now().strftime("%Y%m%d_%H%M%S")}.csv"'
        response['X-Content-Type-Options'] = 'nosniff'

        writer = csv.writer(response)
        writer.writerow(['Weekday', 'Start Time', 'End Time', 'Section', 'Grade', 'Shift', 'Subject'])

        count = 0
        for entry in tt_data['entries']:
            writer.writerow([
                sanitize_csv_value(TeachingDay.WEEKDAY_NAMES.get(entry.weekday, str(entry.weekday))),
                sanitize_csv_value(entry.start_time.strftime('%H:%M')),
                sanitize_csv_value(entry.end_time.strftime('%H:%M')),
                sanitize_csv_value(entry.section.name),
                sanitize_csv_value(entry.section.grade_level.name),
                sanitize_csv_value(entry.period.shift.name),
                sanitize_csv_value(entry.subject.name),
            ])
            count += 1

        record_audit_event(
            request=request,
            actor=request.user,
            event_type="timetable.teacher_exported_csv",
            object_type="StaffMember",
            object_id=str(staff.pk),
            metadata={'staff_number': staff.staff_number, 'entries_count': count}
        )

        return response


class TeacherWorkloadView(TimetableBasePermissionMixin, TemplateView):
    """Workload report: weekly periods per teacher with shift breakdown."""
    required_permission = 'timetable.view'
    template_name = 'timetable/teacher_workload.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        current_year = AcademicYear.objects.filter(is_current=True).first()
        workloads = get_teacher_weekly_load(current_year)
        ctx.update({
            'current_year': current_year,
            'workloads': workloads,
        })
        return ctx


class AttentionListView(TimetableBasePermissionMixin, TemplateView):
    """Entries needing attention: list with direct links to resolve."""
    required_permission = 'timetable.view'
    template_name = 'timetable/attention_list.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        current_year = AcademicYear.objects.filter(is_current=True).first()
        attention_items = get_entries_needing_attention(current_year)
        ctx.update({
            'current_year': current_year,
            'attention_items': attention_items,
        })
        return ctx
