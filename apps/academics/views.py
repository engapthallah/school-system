from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.shortcuts import render, redirect, get_object_or_404
from django.views import View
from django.views.generic import TemplateView

from apps.accounts.mixins import RoleRequiredMixin
from apps.accounts.permissions import RoleCode
from apps.academics.selectors import get_academic_setup_summary, get_all_academic_years, get_all_grade_levels, get_sections_for_year, get_all_shifts
from apps.academics.services import set_current_academic_year, copy_sections_from_previous_year, archive_section, archive_academic_entity
from apps.academics.models import AcademicYear, Term, GradeLevel, Section, Subject, Shift
from apps.academics.forms import AcademicYearForm, TermForm, GradeLevelForm, SectionForm, SubjectForm, ShiftForm


class AcademicSetupHubView(LoginRequiredMixin, RoleRequiredMixin, TemplateView):
    """Academic setup hub showing structure counts ONLY (zero student data)."""
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]
    template_name = 'academics/hub.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['summary'] = get_academic_setup_summary()
        context['years'] = get_all_academic_years()
        context['grade_levels'] = get_all_grade_levels()
        context['shifts'] = get_all_shifts()
        context['year_form'] = AcademicYearForm()
        context['term_form'] = TermForm()
        context['grade_form'] = GradeLevelForm()
        context['section_form'] = SectionForm()
        context['subject_form'] = SubjectForm()
        context['shift_form'] = ShiftForm()
        return context


class SetCurrentYearView(LoginRequiredMixin, RoleRequiredMixin, View):
    """Action view to switch the active current academic year atomically."""
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, year_id, *args, **kwargs):
        year = set_current_academic_year(year_id)
        messages.success(request, f"'{year.name}' is now set as the current active academic year.")
        return redirect('academics:hub')


class CopySectionsView(LoginRequiredMixin, RoleRequiredMixin, View):
    """Action view to copy sections from previous year to target year."""
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, *args, **kwargs):
        source_id = request.POST.get('source_year_id')
        target_id = request.POST.get('target_year_id')
        preview = request.POST.get('preview') == 'true'

        if not source_id or not target_id:
            messages.error(request, "Please select both source and target academic years.")
            return redirect('academics:hub')

        if preview:
            items = copy_sections_from_previous_year(source_id, target_id, preview_only=True)
            messages.info(request, f"Preview: {len(items)} sections will be created in target year.")
        else:
            created = copy_sections_from_previous_year(source_id, target_id, preview_only=False)
            messages.success(request, f"Successfully created {len(created)} sections in target academic year.")
        
        return redirect('academics:hub')


class AcademicYearCreateView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, *args, **kwargs):
        form = AcademicYearForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Academic year created successfully.")
        else:
            messages.error(request, f"Error creating academic year: {form.errors.as_text()}")
        return redirect('academics:hub')


class TermCreateView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, *args, **kwargs):
        form = TermForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Term created successfully.")
        else:
            messages.error(request, f"Error creating term: {form.errors.as_text()}")
        return redirect('academics:hub')


class GradeLevelCreateView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, *args, **kwargs):
        form = GradeLevelForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Grade level created successfully.")
        else:
            messages.error(request, f"Error creating grade level: {form.errors.as_text()}")
        return redirect('academics:hub')


class SectionCreateView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]

    def post(self, request, *args, **kwargs):
        form = SectionForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Section created successfully.")
        else:
            messages.error(request, f"Error creating section: {form.errors.as_text()}")
        return redirect('academics:hub')


class SubjectCreateView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, *args, **kwargs):
        form = SubjectForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Subject created successfully.")
        else:
            messages.error(request, f"Error creating subject: {form.errors.as_text()}")
        return redirect('academics:hub')


class AcademicYearUpdateView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, pk, *args, **kwargs):
        year = get_object_or_404(AcademicYear, pk=pk)
        form = AcademicYearForm(request.POST, instance=year)
        if form.is_valid():
            form.save()
            messages.success(request, f"Academic year '{year.name}' updated.")
        else:
            messages.error(request, f"Error updating academic year: {form.errors.as_text()}")
        return redirect('academics:hub')


class AcademicYearArchiveView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, pk, *args, **kwargs):
        year = get_object_or_404(AcademicYear, pk=pk)
        try:
            archive_academic_entity('academic_year', year, actor=request.user)
            messages.success(request, f"Academic year '{year.name}' archived successfully.")
        except ValidationError as e:
            messages.error(request, str(e))
        return redirect('academics:hub')


class TermUpdateView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, pk, *args, **kwargs):
        term = get_object_or_404(Term, pk=pk)
        form = TermForm(request.POST, instance=term)
        if form.is_valid():
            form.save()
            messages.success(request, f"Term '{term.name}' updated.")
        else:
            messages.error(request, f"Error updating term: {form.errors.as_text()}")
        return redirect('academics:hub')


class TermArchiveView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, pk, *args, **kwargs):
        term = get_object_or_404(Term, pk=pk)
        try:
            archive_academic_entity('term', term, actor=request.user)
            messages.success(request, f"Term '{term.name}' archived successfully.")
        except ValidationError as e:
            messages.error(request, str(e))
        return redirect('academics:hub')


class GradeLevelUpdateView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, pk, *args, **kwargs):
        grade = get_object_or_404(GradeLevel, pk=pk)
        form = GradeLevelForm(request.POST, instance=grade)
        if form.is_valid():
            form.save()
            messages.success(request, f"Grade level '{grade.name}' updated.")
        else:
            messages.error(request, f"Error updating grade level: {form.errors.as_text()}")
        return redirect('academics:hub')


class GradeLevelArchiveView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, pk, *args, **kwargs):
        grade = get_object_or_404(GradeLevel, pk=pk)
        try:
            archive_academic_entity('grade_level', grade, actor=request.user)
            messages.success(request, f"Grade level '{grade.name}' archived successfully.")
        except ValidationError as e:
            messages.error(request, str(e))
        return redirect('academics:hub')


class SectionUpdateView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]

    def post(self, request, pk, *args, **kwargs):
        section = get_object_or_404(Section, pk=pk)
        form = SectionForm(request.POST, instance=section)
        if form.is_valid():
            form.save()
            messages.success(request, f"Section '{section.name}' updated.")
        else:
            messages.error(request, f"Error updating section: {form.errors.as_text()}")
        return redirect('academics:hub')


class SectionArchiveView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]

    def post(self, request, pk, *args, **kwargs):
        section = get_object_or_404(Section, pk=pk)
        try:
            archive_academic_entity('section', section, actor=request.user)
            messages.success(request, f"Section '{section.name}' archived successfully.")
        except ValidationError as e:
            messages.error(request, str(e))
        return redirect('academics:hub')


class SubjectUpdateView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, pk, *args, **kwargs):
        subject = get_object_or_404(Subject, pk=pk)
        form = SubjectForm(request.POST, instance=subject)
        if form.is_valid():
            form.save()
            messages.success(request, f"Subject '{subject.name}' updated.")
        else:
            messages.error(request, f"Error updating subject: {form.errors.as_text()}")
        return redirect('academics:hub')


class SubjectArchiveView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, pk, *args, **kwargs):
        subject = get_object_or_404(Subject, pk=pk)
        try:
            archive_academic_entity('subject', subject, actor=request.user)
            messages.success(request, f"Subject '{subject.name}' archived successfully.")
        except ValidationError as e:
            messages.error(request, str(e))
        return redirect('academics:hub')


class ShiftCreateView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, *args, **kwargs):
        form = ShiftForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Shift created successfully.")
        else:
            messages.error(request, f"Error creating shift: {form.errors.as_text()}")
        return redirect('academics:hub')


class ShiftUpdateView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, pk, *args, **kwargs):
        shift = get_object_or_404(Shift, pk=pk)
        form = ShiftForm(request.POST, instance=shift)
        if form.is_valid():
            form.save()
            messages.success(request, f"Shift '{shift.name}' updated.")
        else:
            messages.error(request, f"Error updating shift: {form.errors.as_text()}")
        return redirect('academics:hub')


class ShiftArchiveView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, pk, *args, **kwargs):
        shift = get_object_or_404(Shift, pk=pk)
        try:
            archive_academic_entity('shift', shift, actor=request.user)
            messages.success(request, f"Shift '{shift.name}' archived successfully.")
        except ValidationError as e:
            messages.error(request, str(e))
        return redirect('academics:hub')



