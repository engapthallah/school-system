from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponse, FileResponse, Http404, HttpResponseForbidden
from django.views import View
from django.views.generic import TemplateView
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.utils import timezone

from apps.accounts.mixins import RoleRequiredMixin
from apps.accounts.permissions import RoleCode, user_has_any_role, get_user_role_codes
from apps.accounts.services import record_auth_event
from apps.accounts.models import AuthEvent
from apps.academics.models import Section, AcademicYear, GradeLevel
from apps.core.services import record_audit_event
from apps.core.storage import PrivateFileSystemStorage, UnsafeStoragePath, resolve_inside_root
from apps.students.models import Student, Guardian, StudentGuardian, Enrollment, EnrollmentStatus, StudentStatus, StudentDocument
from apps.students.selectors import (
    students_visible_to, guardians_visible_to, get_student_field_allowlist,
    get_guardian_field_allowlist, get_directory_students_queryset, get_student_change_history,
    can_view_documents
)
from apps.students.services import (
    create_parent_account_for_guardian, save_student_applicant,
    confirm_student_admission, generate_students_csv_export, update_student_status,
    upload_student_document, replace_student_document, archive_student_document,
    upload_student_photo, sanitize_filename, get_registered_profile_tabs
)



class AdmissionWizardView(LoginRequiredMixin, RoleRequiredMixin, TemplateView):
    """Multi-step HTMX Admission Wizard view storing drafts directly in the database as APPLICANT models."""
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]
    template_name = 'students/admission_wizard.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        
        step = int(self.request.GET.get('step', 1))
        context['step'] = step

        applicant_id = self.request.GET.get('applicant_id') or self.request.POST.get('applicant_id')
        applicant = None
        if applicant_id:
            applicant = Student.objects.filter(id=applicant_id, status=StudentStatus.APPLICANT).first()
        context['applicant'] = applicant
        
        allowed_fields = get_student_field_allowlist(user)
        context['can_view_sensitive'] = ('medical_alerts' in allowed_fields)

        context['academic_years'] = AcademicYear.objects.filter(is_active=True)
        context['grade_levels'] = GradeLevel.objects.filter(is_active=True)
        context['sections'] = Section.objects.filter(is_active=True).select_related('grade_level', 'academic_year')

        return context

    def post(self, request, *args, **kwargs):
        user = request.user
        action = request.POST.get('action')
        applicant_id = request.POST.get('applicant_id')

        if action in ['save_applicant', 'next_step']:
            student_data = {
                'first_name': request.POST.get('first_name', '').strip(),
                'last_name': request.POST.get('last_name', '').strip(),
                'date_of_birth': request.POST.get('date_of_birth') or '2015-01-01',
                'gender': request.POST.get('gender', 'MALE'),
                'medical_alerts': request.POST.get('medical_alerts', ''),
                'notes': request.POST.get('notes', ''),
            }
            if applicant_id:
                student_data['id'] = applicant_id

            guardian_data_list = []
            if request.POST.get('guardian_name'):
                guardian_data_list.append({
                    'full_name': request.POST.get('guardian_name'),
                    'phone_number': request.POST.get('guardian_phone'),
                    'relationship': request.POST.get('guardian_relationship', 'MOTHER'),
                    'is_primary_contact': True,
                })
            
            student = save_student_applicant(student_data, guardian_data_list, actor=user)

            if action == 'save_applicant':
                messages.success(request, f"Saved applicant draft for {student.get_full_name()} in database. Resume later enabled.")
                return redirect(f"{request.path}?applicant_id={student.id}&step=1")
            else:
                next_step = int(request.POST.get('step', 1)) + 1
                return redirect(f"{request.path}?applicant_id={student.id}&step={next_step}")

        elif action == 'request_override':
            from apps.students.services import create_capacity_override_request
            student_id = request.POST.get('student_id') or applicant_id
            student = get_object_or_404(Student, id=student_id)
            section_id = request.POST.get('section_id')
            section = get_object_or_404(Section, id=section_id)
            reason = request.POST.get('capacity_override_reason', '')

            create_capacity_override_request(
                student=student,
                section=section,
                academic_year=section.academic_year,
                requested_by=user,
                reason=reason,
                request=request
            )
            messages.info(request, f"Capacity override requested for {student.get_full_name()}. Request submitted to Admin/Head Teacher for approval.")
            return redirect('students:directory')

        elif action == 'confirm_admission':
            student_id = request.POST.get('student_id') or applicant_id
            student = get_object_or_404(Student, id=student_id)
            section_id = request.POST.get('section_id')
            section = get_object_or_404(Section, id=section_id)
            year = section.academic_year
            
            override_reason = request.POST.get('capacity_override_reason', '')
            dup_ack = request.POST.get('duplicate_acknowledged') == 'true'

            try:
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
            except Exception as e:
                messages.error(request, f"Admission failed: {str(e)}")
                return redirect(f"{request.path}?applicant_id={student.id}&step=4")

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

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        section_id = kwargs.get('pk')
        section = get_object_or_404(Section, id=section_id)
        user = request.user
        user_roles = get_user_role_codes(user)

        is_admin_or_staff = user.is_superuser or any(
            r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR, RoleCode.PARENT]
        )
        if not is_admin_or_staff and RoleCode.TEACHER in user_roles:
            from apps.staff.selectors import get_assigned_section_ids_for_teacher
            allowed_sec_ids = get_assigned_section_ids_for_teacher(user, academic_year=section.academic_year)
            if section.id not in allowed_sec_ids:
                record_auth_event(
                    request,
                    AuthEvent.EVENT_PERMISSION_DENIED,
                    user=user,
                    details={'action': 'section_roster_denied', 'section_id': str(section_id)}
                )
                raise PermissionDenied("You are not assigned to this section.")

        self.section = section
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        section = self.section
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

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        student_id = kwargs.get('pk')
        user = request.user
        visible = students_visible_to(user).filter(id=student_id).exists()
        if not visible:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=user,
                details={'action': 'student_profile_denied', 'student_id': str(student_id)}
            )
            raise Http404("Student not found.")

        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        student_id = self.kwargs.get('pk')
        user = self.request.user

        student = get_object_or_404(students_visible_to(user), id=student_id)
        student_fields = get_student_field_allowlist(user)
        guardian_fields = get_guardian_field_allowlist(user)

        student_guardians = StudentGuardian.objects.filter(student=student).select_related('guardian')
        
        can_see_cancelled = user_has_any_role(user, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR])
        show_cancelled = can_see_cancelled and (self.request.GET.get('show_cancelled') == '1')
        enrollments_qs = student.enrollments.all().select_related('academic_year', 'section__grade_level')
        if not show_cancelled:
            enrollments_qs = enrollments_qs.exclude(status=EnrollmentStatus.CANCELLED)
        enrollments = enrollments_qs

        change_history = get_student_change_history(student, user)

        can_docs = can_view_documents(user, student)
        can_manage_docs = user_has_any_role(user, [RoleCode.ADMIN, RoleCode.REGISTRAR])
        all_docs = list(student.documents.select_related('uploaded_by').all()) if can_docs else []
        active_docs = [d for d in all_docs if not d.is_archived]
        archived_docs = [d for d in all_docs if d.is_archived]

        context['student'] = student
        context['student_guardians'] = student_guardians
        context['enrollments'] = enrollments
        context['show_cancelled'] = show_cancelled
        context['can_see_cancelled'] = can_see_cancelled
        context['change_history'] = change_history
        context['can_view_change_history'] = len(change_history) > 0
        context['can_view_sensitive_student'] = ('medical_alerts' in student_fields)
        context['can_view_sensitive_guardian'] = ('national_id_number' in guardian_fields)
        context['can_view_documents'] = can_docs
        context['can_manage_documents'] = can_manage_docs
        context['active_documents'] = active_docs
        context['archived_documents'] = archived_docs
        context['document_types'] = StudentDocument.DOCUMENT_TYPES
        context['registered_tabs'] = get_registered_profile_tabs(user, student)

        # Lifecycle governance data (Stage 6)
        from apps.students.selectors import get_student_lifecycle_timeline
        from apps.students.lifecycle_services import can_manage_student_lifecycle
        context['lifecycle_events'] = get_student_lifecycle_timeline(student, user)
        context['can_manage_lifecycle'] = can_manage_student_lifecycle(user)

        # Sections for transfer/reinstatement (same academic year & active)
        active_enrollment = student.enrollments.filter(status=EnrollmentStatus.ENROLLED).select_related('section', 'academic_year').first()
        context['active_enrollment'] = active_enrollment
        if active_enrollment:
            context['eligible_transfer_sections'] = Section.objects.filter(
                academic_year=active_enrollment.academic_year,
                grade_level=active_enrollment.section.grade_level,
                is_active=True
            ).exclude(id=active_enrollment.section_id)
        else:
            context['eligible_transfer_sections'] = Section.objects.none()

        # Eligible promotion sections (next grade level order)
        if active_enrollment and not active_enrollment.section.grade_level.is_final_level:
            next_grade_order = active_enrollment.section.grade_level.order + 1
            context['eligible_promotion_sections'] = Section.objects.filter(
                grade_level__order=next_grade_order,
                is_active=True
            ).select_related('academic_year', 'grade_level').order_by('academic_year__start_date', 'name')
        else:
            context['eligible_promotion_sections'] = Section.objects.none()

        # Eligible repeat sections (same grade level, active)
        if active_enrollment:
            context['eligible_repeat_sections'] = Section.objects.filter(
                grade_level=active_enrollment.section.grade_level,
                is_active=True
            ).exclude(id=active_enrollment.section_id).select_related('academic_year', 'grade_level').order_by('academic_year__start_date', 'name')
        else:
            context['eligible_repeat_sections'] = Section.objects.none()

        # All active sections for reinstatement
        from apps.academics.models import AcademicYear
        current_year = AcademicYear.objects.filter(is_current=True).first() or AcademicYear.objects.order_by('-start_date').first()
        if current_year:
            context['all_reinstatement_sections'] = Section.objects.filter(
                academic_year=current_year,
                is_active=True
            ).select_related('grade_level').order_by('grade_level__order', 'name')
        else:
            context['all_reinstatement_sections'] = Section.objects.none()

        return context


class ServeStudentDocumentView(LoginRequiredMixin, View):
    """Secured private file download view with exact security headers and access controls."""

    def get(self, request, pk, doc_id, *args, **kwargs):
        student = get_object_or_404(Student, id=pk)
        
        # Verify file belongs to the requested student
        doc = get_object_or_404(StudentDocument, id=doc_id, student=student)

        if not can_view_documents(request.user, student):
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'action': 'download_document_denied', 'student_id': str(pk), 'document_id': str(doc_id)}
            )
            return HttpResponseForbidden("Permission denied.")

        storage = PrivateFileSystemStorage()
        try:
            resolved_path = resolve_inside_root(storage.location, doc.file_path)
        except UnsafeStoragePath:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'action': 'path_traversal_prohibited', 'file_path': doc.file_path}
            )
            return HttpResponseForbidden("Path traversal attempt prohibited.")

        if not resolved_path.is_file():
            raise Http404("Document file not found in storage.")

        file_obj = resolved_path.open('rb')
        response = FileResponse(file_obj, content_type=doc.detected_content_type or 'application/octet-stream')

        clean_filename = sanitize_filename(doc.original_filename)
        response['Content-Disposition'] = f'attachment; filename="{clean_filename}"'
        response['X-Content-Type-Options'] = 'nosniff'
        response['Content-Security-Policy'] = "sandbox"
        response['Cache-Control'] = 'private, no-store'

        record_audit_event(
            request=request,
            event_type='DOCUMENT_DOWNLOADED',
            actor=request.user,
            object_type='StudentDocument',
            object_id=doc.id,
            metadata={'student_id': str(student.id), 'original_filename': doc.original_filename}
        )

        return response


class ServeStudentPhotoView(LoginRequiredMixin, View):
    """Secured photo serving view following row-level visibility rules."""

    def get(self, request, pk, *args, **kwargs):
        visible_students = students_visible_to(request.user)
        if not visible_students.filter(id=pk).exists():
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'action': 'view_photo_denied', 'student_id': str(pk)}
            )
            return HttpResponseForbidden("Permission denied.")

        student = get_object_or_404(Student, id=pk)
        storage = PrivateFileSystemStorage()

        resolved_photo = None
        if student.photo and student.photo.name:
            try:
                resolved_photo = resolve_inside_root(storage.location, student.photo.name)
            except UnsafeStoragePath:
                record_auth_event(
                    request,
                    AuthEvent.EVENT_PERMISSION_DENIED,
                    user=request.user,
                    details={'action': 'path_traversal_prohibited', 'file_path': student.photo.name}
                )
                return HttpResponseForbidden("Path traversal attempt prohibited.")

        if resolved_photo is not None and resolved_photo.is_file():
            file_obj = resolved_photo.open('rb')
            import magic
            content = file_obj.read()
            file_obj.seek(0)
            try:
                mime = magic.from_buffer(content[:4096], mime=True)
            except Exception:
                mime = 'image/jpeg'

            response = FileResponse(file_obj, content_type=mime)
            response['X-Content-Type-Options'] = 'nosniff'
            response['Cache-Control'] = 'private'

            record_audit_event(
                request=request,
                event_type='PHOTO_VIEWED',
                actor=request.user,
                object_type='Student',
                object_id=student.id,
                metadata={'student_id': str(student.id)}
            )
            return response

        # Fallback neutral SVG avatar placeholder
        svg_avatar = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="#9CA3AF" class="w-full h-full"><path fill-rule="evenodd" d="M7.5 6a4.5 4.5 0 119 0 4.5 4.5 0 01-9 0zM3.751 20.105a8.25 8.25 0 0116.498 0 .75.75 0 01-.437.695A18.683 18.683 0 0112 22.5c-2.786 0-5.433-.6-7.812-1.7a.75.75 0 01-.437-.695z" clip-rule="evenodd" /></svg>"""
        response = HttpResponse(svg_avatar, content_type='image/svg+xml')
        response['X-Content-Type-Options'] = 'nosniff'
        response['Cache-Control'] = 'private'
        return response


class UploadStudentDocumentView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.REGISTRAR]

    def post(self, request, pk, *args, **kwargs):
        student = get_object_or_404(Student, id=pk)
        if not user_has_any_role(request.user, [RoleCode.ADMIN, RoleCode.REGISTRAR]):
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'action': 'upload_document_denied', 'student_id': str(pk)}
            )
            return HttpResponseForbidden("Permission denied.")

        document_type = request.POST.get('document_type', 'OTHER')
        uploaded_file = request.FILES.get('file')

        try:
            doc = upload_student_document(
                student=student,
                document_type=document_type,
                uploaded_file=uploaded_file,
                user=request.user,
                request=request
            )
            messages.success(request, f"Uploaded document '{doc.original_filename}'.")
        except Exception as e:
            messages.error(request, f"Upload failed: {str(e)}")

        return redirect('students:profile', pk=student.id)


class ReplaceStudentDocumentView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.REGISTRAR]

    def post(self, request, pk, doc_id, *args, **kwargs):
        student = get_object_or_404(Student, id=pk)
        doc = get_object_or_404(StudentDocument, id=doc_id, student=student)

        if not user_has_any_role(request.user, [RoleCode.ADMIN, RoleCode.REGISTRAR]):
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'action': 'replace_document_denied', 'student_id': str(pk), 'document_id': str(doc_id)}
            )
            return HttpResponseForbidden("Permission denied.")

        uploaded_file = request.FILES.get('file')

        try:
            new_doc = replace_student_document(
                existing_doc=doc,
                uploaded_file=uploaded_file,
                user=request.user,
                request=request
            )
            messages.success(request, f"Replaced document with '{new_doc.original_filename}'.")
        except Exception as e:
            messages.error(request, f"Replacement failed: {str(e)}")

        return redirect('students:profile', pk=student.id)


class ArchiveStudentDocumentView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.REGISTRAR]

    def post(self, request, pk, doc_id, *args, **kwargs):
        student = get_object_or_404(Student, id=pk)
        doc = get_object_or_404(StudentDocument, id=doc_id, student=student)

        if not user_has_any_role(request.user, [RoleCode.ADMIN, RoleCode.REGISTRAR]):
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'action': 'archive_document_denied', 'student_id': str(pk), 'document_id': str(doc_id)}
            )
            return HttpResponseForbidden("Permission denied.")

        try:
            archive_student_document(doc=doc, user=request.user, request=request)
            messages.success(request, f"Archived document '{doc.original_filename}'.")
        except Exception as e:
            messages.error(request, f"Archiving failed: {str(e)}")

        return redirect('students:profile', pk=student.id)


class UploadStudentPhotoView(LoginRequiredMixin, RoleRequiredMixin, View):
    allowed_roles = [RoleCode.ADMIN, RoleCode.REGISTRAR]

    def post(self, request, pk, *args, **kwargs):
        student = get_object_or_404(Student, id=pk)

        if not user_has_any_role(request.user, [RoleCode.ADMIN, RoleCode.REGISTRAR]):
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'action': 'upload_photo_denied', 'student_id': str(pk)}
            )
            return HttpResponseForbidden("Permission denied.")

        uploaded_file = request.FILES.get('photo')

        try:
            upload_student_photo(student=student, uploaded_file=uploaded_file, user=request.user, request=request)
            messages.success(request, f"Updated photo for {student.get_full_name()}.")
        except Exception as e:
            messages.error(request, f"Photo upload failed: {str(e)}")

        return redirect('students:profile', pk=student.id)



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

        import phonenumbers
        try:
            parsed = phonenumbers.parse(guardian.phone_number, None)
            if not phonenumbers.is_valid_number(parsed) and phonenumbers.is_possible_number(parsed):
                messages.warning(
                    request,
                    f"Notice: Phone number {guardian.phone_number} is possible but failed strict validity check."
                )
        except Exception:
            pass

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


class PendingOverridesView(LoginRequiredMixin, RoleRequiredMixin, TemplateView):
    """Pending section capacity override requests view for Admin and Head Teacher."""
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]
    template_name = 'students/pending_overrides.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from apps.students.models import CapacityOverrideRequest, CapacityOverrideStatus
        context['pending_requests'] = CapacityOverrideRequest.objects.filter(
            status=CapacityOverrideStatus.PENDING
        ).select_related('student', 'section__grade_level', 'academic_year', 'requested_by')
        return context


class DecideOverrideRequestView(LoginRequiredMixin, RoleRequiredMixin, View):
    """Action view to approve or reject a capacity override request."""
    allowed_roles = [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]

    def post(self, request, pk, *args, **kwargs):
        from apps.students.models import CapacityOverrideRequest
        from apps.students.services import decide_capacity_override_request

        override_req = get_object_or_404(CapacityOverrideRequest, pk=pk)
        action = request.POST.get('action')  # APPROVE or REJECT
        decision_note = request.POST.get('decision_note', '')

        try:
            decide_capacity_override_request(
                override_req=override_req,
                action=action,
                decided_by=request.user,
                decision_note=decision_note,
                request=request
            )
            messages.success(request, f"Capacity override request for {override_req.student} successfully {action.lower()}d.")
        except Exception as e:
            messages.error(request, f"Error processing override decision: {str(e)}")

        return redirect('students:pending_overrides')


