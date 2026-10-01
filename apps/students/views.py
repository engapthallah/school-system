from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import render, redirect, get_object_or_404
from django.views import View
from django.views.generic import TemplateView

from apps.accounts.mixins import RoleRequiredMixin
from apps.accounts.permissions import RoleCode, user_has_any_role
from apps.academics.models import Section
from apps.students.models import Student, Guardian, StudentGuardian, Enrollment, EnrollmentStatus, StudentStatus
from apps.students.selectors import students_visible_to, guardians_visible_to, get_student_field_allowlist, get_guardian_field_allowlist
from apps.students.services import create_parent_account_for_guardian


class StudentDirectoryView(LoginRequiredMixin, TemplateView):
    template_name = 'students/directory.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        
        # Row-level scoping
        students_qs = students_visible_to(user)
        
        # Field-level allowlist
        allowed_fields = get_student_field_allowlist(user)
        
        search_query = self.request.GET.get('q', '').strip()
        if search_query:
            students_qs = students_qs.filter(
                Student.objects.filter(
                    first_name__icontains=search_query
                ) | Student.objects.filter(
                    last_name__icontains=search_query
                ) | Student.objects.filter(
                    admission_number__icontains=search_query
                )
            )

        context['students'] = students_qs[:100]
        context['search_query'] = search_query
        context['allowed_fields'] = allowed_fields
        context['can_view_sensitive'] = ('medical_alerts' in allowed_fields)
        return context


class SectionRosterView(LoginRequiredMixin, TemplateView):
    """Section roster view displaying enrolled students and capacity usage (lives in students app)."""
    template_name = 'students/section_roster.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        section_id = self.kwargs.get('pk')
        section = get_object_or_404(Section, id=section_id)
        user = self.request.user

        # Get scoped student list enrolled in this section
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

        context['student'] = student
        context['student_guardians'] = student_guardians
        context['enrollments'] = enrollments
        context['can_view_sensitive_student'] = ('medical_alerts' in student_fields)
        context['can_view_sensitive_guardian'] = ('national_id_number' in guardian_fields)
        return context


class CreateParentAccountView(LoginRequiredMixin, RoleRequiredMixin, View):
    """View to create or link Parent account for Guardian with confirmation handling."""
    allowed_roles = [RoleCode.ADMIN, RoleCode.REGISTRAR]

    def post(self, request, guardian_id, *args, **kwargs):
        guardian = get_object_or_404(Guardian, id=guardian_id)
        confirmed_user_id = request.POST.get('confirmed_user_id')

        res = create_parent_account_for_guardian(guardian, request.user, confirmed_user_id=confirmed_user_id)

        if res.get('requires_confirmation'):
            # Return prompt modal data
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
