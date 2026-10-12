import csv
import io
from django.shortcuts import render, redirect, get_object_or_404
from django.views import View
from django.views.generic import TemplateView
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.http import HttpResponse, HttpResponseForbidden
from django.utils import timezone

from django.conf import settings
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

from apps.core.services import record_audit_event
from apps.accounts.models import User
from apps.accounts.permissions import RoleCode, user_has_any_role, get_user_role_codes
from apps.academics.models import AcademicYear, Section, GradeLevel
from apps.students.models import (
    Student, StudentLifecycleEvent, LifecycleActionType, EnrollmentStatus
)
from apps.students.selectors import (
    get_lifecycle_audit_queryset,
    get_enrollment_summary_report_data,
    get_withdrawals_and_transfers_report_data,
    get_promotion_outcome_report_data
)
from apps.students.lifecycle_services import (
    transfer_student_section,
    withdraw_student,
    transfer_out_student,
    graduate_student,
    reinstate_student,
    suspend_student,
    unsuspend_student,
    promote_student,
    repeat_student,
    can_manage_student_lifecycle,
    can_view_lifecycle_audit,
    count_attendance_records_on_or_after,
    LifecycleValidationError
)
from apps.students.services import sanitize_csv_cell


class StudentLifecycleActionView(LoginRequiredMixin, View):
    """
    Handles POST requests for individual student lifecycle actions:
    - transfer_section
    - withdraw
    - transfer_out
    - graduate
    - reinstate
    - suspend
    - unsuspend
    """
    def post(self, request, pk, *args, **kwargs):
        student = get_object_or_404(Student, id=pk)
        action = request.POST.get('action')
        effective_date_str = request.POST.get('effective_date')
        reason = request.POST.get('reason', '').strip()
        user = request.user

        if not can_manage_student_lifecycle(user):
            raise PermissionDenied("You do not have permission to execute student lifecycle actions.")

        effective_date = None
        if effective_date_str:
            try:
                effective_date = timezone.datetime.strptime(effective_date_str, '%Y-%m-%d').date()
            except ValueError:
                messages.error(request, "Invalid effective date format.")
                return redirect(f"{request.path}?tab=lifecycle")

        try:
            if action == 'transfer_section':
                target_section_id = request.POST.get('target_section_id')
                if not target_section_id:
                    raise ValidationError("Please select a target section.")
                target_section = get_object_or_404(Section, id=target_section_id)
                cap_override = request.POST.get('capacity_override_reason', '').strip() or None
                transfer_student_section(
                    student=student,
                    target_section=target_section,
                    effective_date=effective_date,
                    reason=reason,
                    actor=user,
                    capacity_override_reason=cap_override
                )
                messages.success(request, f"Successfully transferred {student.get_full_name()} to {target_section.grade_level.name} - {target_section.name}.")

            elif action == 'withdraw':
                withdraw_student(
                    student=student,
                    effective_date=effective_date,
                    reason=reason,
                    actor=user
                )
                messages.success(request, f"Successfully recorded withdrawal for {student.get_full_name()}.")

            elif action == 'transfer_out':
                destination_school = request.POST.get('destination_school', '').strip()
                transfer_out_student(
                    student=student,
                    destination_school=destination_school,
                    effective_date=effective_date,
                    reason=reason,
                    actor=user
                )
                messages.success(request, f"Successfully transferred out {student.get_full_name()}.")

            elif action == 'graduate':
                graduate_student(
                    student=student,
                    effective_date=effective_date,
                    reason=reason,
                    actor=user
                )
                messages.success(request, f"Congratulations! Successfully graduated {student.get_full_name()}.")

            elif action == 'reinstate':
                target_section_id = request.POST.get('target_section_id')
                if not target_section_id:
                    raise ValidationError("Please select a target section for reinstatement.")
                target_section = get_object_or_404(Section, id=target_section_id)
                cap_override = request.POST.get('capacity_override_reason', '').strip() or None
                reinstate_student(
                    student=student,
                    target_section=target_section,
                    effective_date=effective_date,
                    reason=reason,
                    actor=user,
                    capacity_override_reason=cap_override
                )
                messages.success(request, f"Successfully reinstated {student.get_full_name()} into {target_section.grade_level.name} - {target_section.name}.")

            elif action == 'suspend':
                suspend_student(
                    student=student,
                    effective_date=effective_date,
                    reason=reason,
                    actor=user
                )
                messages.warning(request, f"Student {student.get_full_name()} has been suspended.")

            elif action == 'unsuspend':
                unsuspend_student(
                    student=student,
                    effective_date=effective_date,
                    reason=reason,
                    actor=user
                )
                messages.success(request, f"Student {student.get_full_name()} has been unsuspended.")

            elif action == 'promote':
                target_section_id = request.POST.get('target_section_id')
                if not target_section_id:
                    raise ValidationError("Please select a target section for promotion.")
                target_section = get_object_or_404(Section, id=target_section_id)
                cap_override = request.POST.get('capacity_override_reason', '').strip() or None
                promote_student(
                    student=student,
                    target_section=target_section,
                    effective_date=effective_date,
                    reason=reason,
                    actor=user,
                    capacity_override_reason=cap_override
                )
                messages.success(request, f"Successfully promoted {student.get_full_name()} to {target_section.grade_level.name} - {target_section.name}.")

            elif action == 'repeat':
                target_section_id = request.POST.get('target_section_id')
                if not target_section_id:
                    raise ValidationError("Please select a target section for grade retention.")
                target_section = get_object_or_404(Section, id=target_section_id)
                cap_override = request.POST.get('capacity_override_reason', '').strip() or None
                repeat_student(
                    student=student,
                    target_section=target_section,
                    effective_date=effective_date,
                    reason=reason,
                    actor=user,
                    capacity_override_reason=cap_override
                )
                messages.success(request, f"Successfully retained {student.get_full_name()} in {target_section.grade_level.name} - {target_section.name}.")

            else:
                messages.error(request, f"Unknown lifecycle action '{action}'.")

            if effective_date and action in ['transfer_section', 'withdraw', 'transfer_out', 'graduate']:
                overlapping = count_attendance_records_on_or_after(student, effective_date)
                if overlapping > 0:
                    messages.warning(
                        request,
                        f"Notice: {overlapping} attendance record(s) exist for {student.get_full_name()} "
                        f"on or after {effective_date}. Existing attendance records are preserved and were not deleted."
                    )

        except (ValidationError, LifecycleValidationError) as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            messages.error(request, f"Action failed: {msg}")

        return redirect(f"/students/{student.id}/?tab=lifecycle")


class CheckEffectiveDateAttendanceImpactView(LoginRequiredMixin, View):
    """
    HTMX endpoint to inspect how many attendance records exist on or after a proposed effective date.
    Reports attendance record counts before confirming.
    """
    def get(self, request, pk, *args, **kwargs):
        student = get_object_or_404(Student, id=pk)
        date_str = request.GET.get('effective_date')
        if not date_str:
            return HttpResponse("")
        try:
            eff_date = timezone.datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            return HttpResponse("")

        count = count_attendance_records_on_or_after(student, eff_date)
        if count > 0:
            return HttpResponse(
                f'<div class="p-2.5 bg-amber-50 dark:bg-amber-900/30 border border-amber-200 dark:border-amber-800 rounded text-xs text-amber-800 dark:text-amber-200">'
                f'⚠️ <strong>Notice:</strong> {count} attendance record(s) exist on or after {eff_date}. '
                f'Existing attendance records are preserved and will NOT be deleted or altered.'
                f'</div>'
            )
        return HttpResponse("")


class StudentAuditLogView(LoginRequiredMixin, TemplateView):
    """
    Append-only governance audit log view with filtering, pagination, and CSV export.
    """
    template_name = 'students/audit_log.html'

    def dispatch(self, request, *args, **kwargs):
        if not can_view_lifecycle_audit(request.user):
            raise PermissionDenied("You do not have permission to view lifecycle audit logs.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        action_type = self.request.GET.get('action')
        actor_id = self.request.GET.get('user') or self.request.GET.get('actor')
        student_query = self.request.GET.get('student', '').strip()
        date_from = self.request.GET.get('date_from')
        date_to = self.request.GET.get('date_to')

        qs = get_lifecycle_audit_queryset(
            user=user,
            actor_id=actor_id,
            action_type=action_type,
            date_from=date_from,
            date_to=date_to,
            search_student=student_query
        )

        paginator = Paginator(qs, 25)
        page_num = self.request.GET.get('page', 1)
        page_obj = paginator.get_page(page_num)

        context['page_obj'] = page_obj
        context['events'] = page_obj.object_list
        context['action_choices'] = LifecycleActionType.CHOICES
        context['selected_action'] = action_type
        context['date_from'] = date_from
        context['date_to'] = date_to
        context['selected_actor'] = actor_id
        context['student_query'] = student_query
        context['actors'] = User.objects.filter(is_active=True).order_by('first_name', 'last_name').only('id', 'first_name', 'last_name', 'phone_number')
        return context


class ExportStudentAuditCSVView(LoginRequiredMixin, View):
    """
    Exports filtered lifecycle audit logs to CSV with formula injection defense.
    """
    def get(self, request, *args, **kwargs):
        if not can_view_lifecycle_audit(request.user):
            return HttpResponseForbidden("Permission denied.")

        action_type = request.GET.get('action')
        actor_id = request.GET.get('user') or request.GET.get('actor')
        student_query = request.GET.get('student', '').strip()
        date_from = request.GET.get('date_from')
        date_to = request.GET.get('date_to')

        qs = get_lifecycle_audit_queryset(
            user=request.user,
            actor_id=actor_id,
            action_type=action_type,
            date_from=date_from,
            date_to=date_to,
            search_student=student_query
        )

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            sanitize_csv_cell(h) for h in [
                "Timestamp", "Effective Date", "Student Name", "Admission No",
                "Action", "Old Status", "New Status", "Reason", "Actor"
            ]
        ])

        count = 0
        for ev in qs:
            count += 1
            writer.writerow([
                sanitize_csv_cell(ev.created_at.strftime('%Y-%m-%d %H:%M:%S')),
                sanitize_csv_cell(str(ev.effective_date)),
                sanitize_csv_cell(ev.student.get_full_name()),
                sanitize_csv_cell(ev.student.admission_number or "Pending"),
                sanitize_csv_cell(ev.get_action_type_display()),
                sanitize_csv_cell(ev.old_status or "-"),
                sanitize_csv_cell(ev.new_status or "-"),
                sanitize_csv_cell(ev.reason),
                sanitize_csv_cell(ev.actor.get_full_name() if ev.actor else "System")
            ])

        record_audit_event(
            request=request,
            event_type='LIFECYCLE_AUDIT_CSV_EXPORT',
            actor=request.user,
            object_type='StudentLifecycleEvent',
            metadata={'count': count}
        )

        filename = f"lifecycle_audit_log_{timezone.now().strftime('%Y%m%d_%H%M%S')}.csv"
        response = HttpResponse(output.getvalue(), content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class LifecycleReportsHubView(LoginRequiredMixin, TemplateView):
    """
    Comprehensive reports hub:
    - Enrollment Summary by Year/Grade/Section & Capacity Utilization
    - Withdrawals and Transfers Report
    - Promotion Outcomes Report
    """
    template_name = 'students/reports_hub.html'

    def dispatch(self, request, *args, **kwargs):
        user_roles = get_user_role_codes(request.user)
        if not (request.user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR])):
            raise PermissionDenied("You do not have permission to view lifecycle reports.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        report_type = self.request.GET.get('type', 'enrollment_summary')
        year_id = self.request.GET.get('year')
        date_from = self.request.GET.get('date_from')
        date_to = self.request.GET.get('date_to')
        outcome_filter = self.request.GET.get('outcome')

        years = AcademicYear.objects.all().order_by('-start_date')
        context['years'] = years
        context['selected_year_id'] = year_id
        context['report_type'] = report_type
        context['date_from'] = date_from
        context['date_to'] = date_to
        context['outcome_filter'] = outcome_filter

        if report_type == 'enrollment_summary':
            summary_data = get_enrollment_summary_report_data(year_id)
            context['summary'] = summary_data
        elif report_type == 'withdrawals_transfers':
            departures = get_withdrawals_and_transfers_report_data(year_id, date_from, date_to)
            context['departures'] = departures
        elif report_type == 'promotion_outcome':
            promo_data = get_promotion_outcome_report_data(academic_year_id=year_id, outcome=outcome_filter)
            context['promo_data'] = promo_data

        return context


class ExportLifecycleReportCSVView(LoginRequiredMixin, View):
    """
    Export reports to CSV (sanitized against formula injection).
    """
    def get(self, request, *args, **kwargs):
        user_roles = get_user_role_codes(request.user)
        if not (request.user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR])):
            return HttpResponseForbidden("Permission denied.")

        report_type = request.GET.get('type', 'enrollment_summary')
        year_id = request.GET.get('year')

        output = io.StringIO()
        writer = csv.writer(output)

        if report_type == 'enrollment_summary':
            data = get_enrollment_summary_report_data(year_id)
            writer.writerow([sanitize_csv_cell(h) for h in [
                "Grade Level", "Section", "Capacity", "Enrolled Students",
                "Available Seats", "Utilization %", "Status"
            ]])
            for row in data['sections']:
                status_str = "Over Capacity" if row['is_over_capacity'] else ("Full" if row['is_full'] else "Available")
                writer.writerow([
                    sanitize_csv_cell(row['grade_name']),
                    sanitize_csv_cell(row['section_name']),
                    row['capacity'],
                    row['enrolled_count'],
                    row['available_seats'],
                    f"{row['utilization_pct']}%",
                    sanitize_csv_cell(status_str)
                ])
            filename = f"enrollment_capacity_report_{timezone.now().strftime('%Y%m%d')}.csv"

        elif report_type == 'promotion_outcome':
            outcome_filter = request.GET.get('outcome')
            data = get_promotion_outcome_report_data(academic_year_id=year_id, outcome=outcome_filter)
            writer.writerow([sanitize_csv_cell(h) for h in [
                "Academic Year", "Student Name", "Admission No", "Outcome",
                "Source Section", "Target Section", "Date Executed"
            ]])
            for it in data['items']:
                src = f"{it.source_enrollment.section.grade_level.name} - {it.source_enrollment.section.name}" if it.source_enrollment and it.source_enrollment.section else "-"
                tgt = f"{it.target_enrollment.section.grade_level.name} - {it.target_enrollment.section.name}" if it.target_enrollment and it.target_enrollment.section else "-"
                writer.writerow([
                    sanitize_csv_cell(it.run.source_year.name),
                    sanitize_csv_cell(it.student.get_full_name()),
                    sanitize_csv_cell(it.student.admission_number or "Pending"),
                    sanitize_csv_cell(it.get_outcome_display()),
                    sanitize_csv_cell(src),
                    sanitize_csv_cell(tgt),
                    sanitize_csv_cell(it.run.executed_at.strftime('%Y-%m-%d %H:%M'))
                ])
            filename = f"promotion_outcome_report_{timezone.now().strftime('%Y%m%d')}.csv"

        else:
            departures = get_withdrawals_and_transfers_report_data(year_id)
            writer.writerow([sanitize_csv_cell(h) for h in [
                "Effective Date", "Student Name", "Admission No", "Action",
                "Destination / Reason", "Processed By"
            ]])
            for ev in departures:
                writer.writerow([
                    sanitize_csv_cell(str(ev.effective_date)),
                    sanitize_csv_cell(ev.student.get_full_name()),
                    sanitize_csv_cell(ev.student.admission_number or "Pending"),
                    sanitize_csv_cell(ev.get_action_type_display()),
                    sanitize_csv_cell(ev.reason),
                    sanitize_csv_cell(ev.actor.get_full_name() if ev.actor else "System")
                ])
            filename = f"withdrawals_transfers_report_{timezone.now().strftime('%Y%m%d')}.csv"

        response = HttpResponse(output.getvalue(), content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class ExportLifecycleReportPDFView(LoginRequiredMixin, View):
    """
    Exports lifecycle reports to printable PDF using ReportLab.
    """
    def get(self, request, *args, **kwargs):
        user_roles = get_user_role_codes(request.user)
        if not (request.user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR])):
            return HttpResponseForbidden("Permission denied.")

        report_type = request.GET.get('type', 'enrollment_summary')
        year_id = request.GET.get('year')
        date_from = request.GET.get('date_from')
        date_to = request.GET.get('date_to')
        outcome_filter = request.GET.get('outcome')

        buffer = io.BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=36, leftMargin=36, topMargin=36, bottomMargin=36)
        styles = getSampleStyleSheet()

        title_style = ParagraphStyle(
            'RepTitle', parent=styles['Heading1'], fontSize=16, leading=20, textColor=colors.HexColor('#1e1b4b'), spaceAfter=4
        )
        subtitle_style = ParagraphStyle(
            'RepSub', parent=styles['Normal'], fontSize=9, leading=13, textColor=colors.HexColor('#475569'), spaceAfter=14
        )

        school_name = getattr(settings, 'SCHOOL_NAME', 'School Management System')
        elements = []

        if report_type == 'enrollment_summary':
            data = get_enrollment_summary_report_data(year_id)
            year_name = data['year'].name if data.get('year') else "All Years"
            elements.append(Paragraph(f"{school_name} — Enrollment & Capacity Utilization Report", title_style))
            elements.append(Paragraph(
                f"Academic Year: <b>{year_name}</b> | Generated on: {timezone.now().strftime('%Y-%m-%d %H:%M')} by {request.user.get_full_name}",
                subtitle_style
            ))

            kpi_data = [
                ["Total Enrolled", "Total School Capacity", "Overall Utilization"],
                [str(data['total_enrolled']), str(data['total_capacity']), f"{data['utilization_pct']}%"]
            ]
            kpi_t = Table(kpi_data, colWidths=[180, 180, 180])
            kpi_t.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor('#475569')),
                ('FONTNAME', (0, 0), (-1, -1), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, 0), 9),
                ('FONTSIZE', (0, 1), (-1, 1), 14),
                ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
                ('TOPPADDING', (0, 0), (-1, -1), 6),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
            ]))
            elements.append(kpi_t)
            elements.append(Spacer(1, 14))

            table_rows = [["Grade Level", "Section", "Capacity", "Enrolled", "Available", "Utilization", "Status"]]
            for r in data['sections']:
                status_str = "Over Limit" if r['is_over_capacity'] else ("Full" if r['is_full'] else "Open")
                table_rows.append([
                    r['grade_name'], r['section_name'], str(r['capacity']),
                    str(r['enrolled_count']), str(r['available_seats']),
                    f"{r['utilization_pct']}%", status_str
                ])
            sec_t = Table(table_rows, colWidths=[100, 100, 60, 60, 60, 70, 90])
            sec_t.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#312e81')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 8),
                ('ALIGN', (2, 0), (-1, -1), 'CENTER'),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                ('TOPPADDING', (0, 0), (-1, -1), 4),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#e2e8f0')),
            ]))
            elements.append(sec_t)
            filename = f"enrollment_capacity_report_{timezone.now().strftime('%Y%m%d')}.pdf"

        elif report_type == 'withdrawals_transfers':
            departures = get_withdrawals_and_transfers_report_data(year_id, date_from, date_to)
            elements.append(Paragraph(f"{school_name} — Student Withdrawals & Transfers Movement", title_style))
            elements.append(Paragraph(
                f"Total Records: <b>{len(departures)}</b> | Generated on: {timezone.now().strftime('%Y-%m-%d %H:%M')} by {request.user.get_full_name}",
                subtitle_style
            ))

            table_rows = [["Effective Date", "Student Name", "Admission No", "Type", "Last Section", "Reason / Destination"]]
            for ev in departures:
                table_rows.append([
                    str(ev.effective_date), ev.student.get_full_name(),
                    ev.student.admission_number or "Pending",
                    ev.get_action_type_display(),
                    f"{ev.source_section.grade_level.name} - {ev.source_section.name}" if ev.source_section else "-",
                    ev.reason[:60] + ("..." if len(ev.reason) > 60 else "")
                ])
            dep_t = Table(table_rows, colWidths=[75, 115, 75, 75, 80, 120])
            dep_t.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#881337')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 8),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                ('TOPPADDING', (0, 0), (-1, -1), 4),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#e2e8f0')),
            ]))
            elements.append(dep_t)
            filename = f"withdrawals_transfers_report_{timezone.now().strftime('%Y%m%d')}.pdf"

        else:
            data = get_promotion_outcome_report_data(academic_year_id=year_id, outcome=outcome_filter)
            elements.append(Paragraph(f"{school_name} — Year-End Promotion Outcomes Report", title_style))
            elements.append(Paragraph(
                f"Total Processed: <b>{data['total_processed']}</b> (Promoted: {data['total_promoted']}, Repeated: {data['total_repeated']}, Graduated: {data['total_graduated']}, Withdrawn: {data['total_withdrawn']}) | Generated on: {timezone.now().strftime('%Y-%m-%d %H:%M')}",
                subtitle_style
            ))

            table_rows = [["Student Name", "Admission No", "Outcome", "Source Section", "Target Section"]]
            for it in data['items']:
                src = f"{it.source_enrollment.section.grade_level.name} - {it.source_enrollment.section.name}" if it.source_enrollment and it.source_enrollment.section else "-"
                tgt = f"{it.target_enrollment.section.grade_level.name} - {it.target_enrollment.section.name}" if it.target_enrollment and it.target_enrollment.section else "-"
                table_rows.append([
                    it.student.get_full_name(), it.student.admission_number or "Pending",
                    it.get_outcome_display(), src, tgt
                ])
            pr_t = Table(table_rows, colWidths=[130, 80, 90, 120, 120])
            pr_t.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#065f46')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 8),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                ('TOPPADDING', (0, 0), (-1, -1), 4),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#e2e8f0')),
            ]))
            elements.append(pr_t)
            filename = f"promotion_outcome_report_{timezone.now().strftime('%Y%m%d')}.pdf"

        doc.build(elements)
        response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response

