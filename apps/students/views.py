from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponse
from django.views import View
from django.views.generic import TemplateView
from django.core.paginator import Paginator
from django.utils import timezone

from apps.accounts.mixins import RoleRequiredMixin
from apps.accounts.permissions import RoleCode, user_has_any_role
from apps.academics.models import Section, AcademicYear, GradeLevel
from apps.students.models import Student, Guardian, StudentGuardian, Enrollment, EnrollmentStatus, StudentStatus
from apps.students.selectors import (
    students_visible_to, guardians_visible_to, get_student_field_allowlist,
    get_guardian_field_allowlist, get_directory_students_queryset, get_student_change_history
)
from apps.students.services import (
    create_parent_account_for_guardian, save_student_applicant,
    confirm_student_admission, generate_students_csv_export, update_student_status
)


class AdmissionWizardView(LoginRequiredMixin, RoleRequiredMixin, TemplateView):
    """Multi-step HTMX Admission Wizard view."""
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]
    template_name = 'students/admission_wizard.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        
        step = int(self.request.GET.get('step', 1))
        context['step'] = step
        
        allowed_fields = get_student_field_allowlist(user)
        context['can_view_sensitive'] = ('medical_alerts' in allowed_fields)

        context['academic_years'] = AcademicYear.objects.filter(is_active=True)
        context['grade_levels'] = GradeLevel.objects.filter(is_active=True)
        context['sections'] = Section.objects.filter(is_active=True)

        return context

    def post(self, request, *args, **kwargs):
        user = request.user
        action = request.POST.get('action')

        if action == 'save_applicant':
            student_data = {
                'first_name': request.POST.get('first_name', '').strip(),
                'last_name': request.POST.get('last_name', '').strip(),
                'date_of_birth': request.POST.get('date_of_birth'),
                'gender': request.POST.get('gender', 'MALE'),
                'medical_alerts': request.POST.get('medical_alerts', ''),
                'notes': request.POST.get('notes', ''),
            }
            guardian_data_list = []
            if request.POST.get('guardian_name'):
                guardian_data_list.append({
                    'full_name': request.POST.get('guardian_name'),
                    'phone_number': request.POST.get('guardian_phone'),
                    'relationship': request.POST.get('guardian_relationship', 'MOTHER'),
                    'is_primary_contact': True,
                })
            
            student = save_student_applicant(student_data, guardian_data_list, actor=user)
            messages.success(request, f"Saved applicant draft for {student.get_full_name()}. Admission number not assigned.")
            return redirect('students:directory')

        elif action == 'confirm_admission':
            student_id = request.POST.get('student_id')
            student = get_object_or_404(Student, id=student_id)
            section_id = request.POST.get('section_id')
            section = get_object_or_404(Section, id=section_id)
            year = section.academic_year
            
            override_reason = request.POST.get('capacity_override_reason', '')
            dup_ack = request.POST.get('duplicate_acknowledged') == 'true'

            student, enrollment = confirm_student_admission(
                student=student,
                section=section,
                academic_year=year,
                actor=user,
                capacity_override_reason=override_reason,
                duplicate_acknowledged=dup_ack
            )

            messages.success(request, f"Confirmed admission for {student.get_full_name()}. Assigned Admission #{student.admission_number}.")
            return redirect('students:profile', pk=student.id)

        return redirect('students:directory')


class StudentDirectoryView(LoginRequiredMixin, TemplateView):
    template_name = 'students/directory.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user

        q = self.request.GET.get('q', '').strip()
        grade_id = self.request.GET.get('grade')
        section_id = self.request.GET.get('section')
        status = self.request.GET.get('status')
        year_id = self.request.GET.get('year')

        students_qs = get_directory_students_queryset(user, q, grade_id, section_id, status, year_id)
        paginator = Paginator(students_qs, 25)
        page_num = self.request.GET.get('page', 1)
        page_obj = paginator.get_page(page_num)

        context['page_obj'] = page_obj
        context['students'] = page_obj.object_list
        context['search_query'] = q
        context['grade_id'] = grade_id
        context['section_id'] = section_id
        context['status'] = status
        context['year_id'] = year_id
        context['allowed_fields'] = get_student_field_allowlist(user)
        context['can_export_csv'] = user_has_any_role(user, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR])
        return context


class SectionRosterView(LoginRequiredMixin, TemplateView):
    """Section roster view displaying enrolled students and capacity usage (lives in students app)."""
    template_name = 'students/section_roster.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        section_id = self.kwargs.get('pk')
        section = get_object_or_404(Section, id=section_id)
        user = self.request.user

        visible_students = students_visible_to(user)
        active_enrollments = Enrollment.objects.filter(
            section=section,
            status=EnrollmentStatus.ENROLLED,
            student__in=visible_students
        ).select_related('student')

        capacity_used = active_enrollments.count()
        capacity_percentage = int((capacity_used / section.capacity) * 100) if section.capacity > 0 else 0

        context['section'] = section
        context['enrollments'] = active_enrollments
        context['capacity_used'] = capacity_used
        context['capacity_percentage'] = capacity_percentage
        return context


class StudentProfileView(LoginRequiredMixin, TemplateView):
    template_name = 'students/profile.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        student_id = self.kwargs.get('pk')
        user = self.request.user

        student = get_object_or_404(students_visible_to(user), id=student_id)
        student_fields = get_student_field_allowlist(user)
        guardian_fields = get_guardian_field_allowlist(user)

        student_guardians = StudentGuardian.objects.filter(student=student).select_related('guardian')
        enrollments = student.enrollments.all().select_related('academic_year', 'section__grade_level')
        change_history = get_student_change_history(student, user)

        context['student'] = student
        context['student_guardians'] = student_guardians
        context['enrollments'] = enrollments
        context['change_history'] = change_history
        context['can_view_change_history'] = len(change_history) > 0
        context['can_view_sensitive_student'] = ('medical_alerts' in student_fields)
        context['can_view_sensitive_guardian'] = ('national_id_number' in guardian_fields)
        return context


class StudentStatusUpdateView(LoginRequiredMixin, RoleRequiredMixin, View):
    """Modal action view to update student status with reason auditing."""
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]

    def post(self, request, pk, *args, **kwargs):
        student = get_object_or_404(Student, pk=pk)
        new_status = request.POST.get('new_status')
        reason = request.POST.get('reason', '')

        try:
            update_student_status(student, new_status, reason=reason, actor=request.user)
            messages.success(request, f"Updated status for {student.get_full_name()} to {new_status}.")
        except Exception as e:
            messages.error(request, f"Error updating status: {str(e)}")

        return redirect('students:profile', pk=student.id)


class ExportStudentsCSVView(LoginRequiredMixin, RoleRequiredMixin, View):
    """View to export student directory/roster CSV with formula-injection protection and audit logging."""
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]

    def get(self, request, *args, **kwargs):
        q = request.GET.get('q', '')
        grade_id = request.GET.get('grade')
        section_id = request.GET.get('section')
        status = request.GET.get('status')
        year_id = request.GET.get('year')

        csv_content, row_count = generate_students_csv_export(
            user=request.user, search_query=q, grade_id=grade_id, section_id=section_id, status=status, year_id=year_id
        )

        response = HttpResponse(csv_content, content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="student_export_{timezone.now().strftime("%Y%m%d_%H%M%S")}.csv"'
        response['X-Content-Type-Options'] = 'nosniff'
        return response


class CreateParentAccountView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.REGISTRAR]

    def post(self, request, guardian_id, *args, **kwargs):
        guardian = get_object_or_404(Guardian, id=guardian_id)
        confirmed_user_id = request.POST.get('confirmed_user_id')

        res = create_parent_account_for_guardian(guardian, request.user, confirmed_user_id=confirmed_user_id)

        if res.get('requires_confirmation'):
            messages.warning(
                request,
                f"A user account with phone {guardian.phone_number} already exists for {res['existing_user'].get_full_name}. Please confirm linking."
            )
            return render(request, 'students/_parent_confirm_modal.html', {'guardian': guardian, 'existing_user': res['existing_user']})

        if res.get('temp_password'):
            messages.success(request, f"Created Parent account for {guardian.full_name}. Temporary password: {res['temp_password']}")
        else:
            messages.success(request, f"Linked {guardian.full_name} to existing account {res['linked_user'].get_full_name}.")

        return redirect('students:profile', pk=request.POST.get('student_id') or guardian.guardian_students.first().student.id)

