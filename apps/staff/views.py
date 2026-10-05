import csv
from datetime import date
from django.shortcuts import render, redirect, get_object_or_404
from django.views import View
from django.views.generic import TemplateView, CreateView, UpdateView
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.http import HttpResponse, HttpResponseForbidden, Http404, FileResponse, JsonResponse
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import reverse
from django.db.models import Q
from django.utils import timezone

from apps.accounts.mixins import RoleRequiredMixin, PermissionRequiredMixin
from apps.accounts.permissions import RoleCode, PermissionCode, user_has_any_role, user_has_permission, get_user_role_codes
from apps.accounts.services import record_auth_event
from apps.accounts.models import AuthEvent, User, Role
from apps.core.services import record_audit_event
from apps.core.storage import PrivateFileSystemStorage, UnsafeStoragePath, resolve_inside_root

from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject, GradeLevelSubject
from apps.staff.models import (
    StaffMember, Position, PositionCategory, StaffStatus, StaffEmploymentType,
    ClassTeacherAssignment, SubjectTeacherAssignment, StaffStatusChange
)
from apps.staff.forms import StaffMemberForm, StaffStatusChangeForm
from apps.staff.services import (
    create_staff_member, update_staff_member, update_staff_status,
    create_login_for_staff, change_staff_roles, rehire_staff,
    archive_staff_member, upload_staff_photo,
    assign_class_teacher, assign_subject_teacher,
    assign_class_teacher_to_all_subjects, end_assignment,
    preview_and_copy_assignments, DuplicateStaffError,
    get_teacher_today_schedule_from_registry,
    get_registered_staff_profile_tabs
)
from apps.staff.selectors import (
    get_staff_member_by_id, get_staff_member_by_user,
    get_assigned_section_ids_for_teacher, get_teacher_workload,
    get_sections_without_class_teacher, get_section_subjects_without_teacher,
    get_teacher_classes
)


class StaffBasePermissionMixin:
    """Base mixin to enforce staff module authorization and log permission denials via AuthEvent."""
    required_permission = None
    allowed_roles = []

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        user = request.user
        has_perm = False
        if user.is_superuser:
            has_perm = True
        elif self.required_permission and user_has_permission(user, self.required_permission):
            has_perm = True
        elif self.allowed_roles and user_has_any_role(user, self.allowed_roles):
            has_perm = True

        if not has_perm:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=user,
                details={'path': request.path, 'action': 'staff_access_denied'}
            )
            raise PermissionDenied("You do not have permission to access this staff resource.")

        return super().dispatch(request, *args, **kwargs)


class StaffDirectoryView(StaffBasePermissionMixin, TemplateView):
    """Staff directory with search, filters, pagination, summary chips and HTMX support."""
    required_permission = PermissionCode.STAFF_VIEW
    template_name = 'staff/directory.html'

    def get_template_names(self):
        if self.request.headers.get('HX-Request') == 'true':
            return ['staff/_directory_table.html']
        return [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        request = self.request

        q = request.GET.get('q', '').strip()
        category = request.GET.get('category', '').strip()
        position_id = request.GET.get('position', '').strip()
        status = request.GET.get('status', '').strip()
        shift_id = request.GET.get('shift', '').strip()
        ordering = request.GET.get('ordering', 'last_name').strip()

        qs = StaffMember.objects.filter(is_archived=False).select_related('position', 'user').prefetch_related('shifts')

        if q:
            qs = qs.filter(
                Q(first_name__icontains=q) |
                Q(last_name__icontains=q) |
                Q(staff_number__icontains=q) |
                Q(phone_number__icontains=q)
            )
        if category:
            qs = qs.filter(position__category=category)
        if position_id:
            qs = qs.filter(position_id=position_id)
        if status:
            qs = qs.filter(status=status)
        if shift_id:
            qs = qs.filter(shifts__id=shift_id)

        valid_orderings = ['last_name', '-last_name', 'first_name', '-first_name', 'hire_date', '-hire_date', 'staff_number']
        if ordering in valid_orderings:
            qs = qs.order_by(ordering)
        else:
            qs = qs.order_by('last_name', 'first_name')

        paginator = Paginator(qs, 25)
        page_number = request.GET.get('page', 1)
        page_obj = paginator.get_page(page_number)

        # Summary counts
        all_staff = StaffMember.objects.filter(is_archived=False)
        context['counts'] = {
            'total': all_staff.count(),
            'active': all_staff.filter(status=StaffStatus.ACTIVE).count(),
            'on_leave': all_staff.filter(status=StaffStatus.ON_LEAVE).count(),
            'suspended': all_staff.filter(status=StaffStatus.SUSPENDED).count(),
            'left': all_staff.filter(status=StaffStatus.LEFT).count(),
        }

        context['staff_list'] = page_obj
        context['page_obj'] = page_obj
        context['positions'] = Position.objects.filter(is_active=True).order_by('order', 'title')
        context['shifts'] = Shift.objects.filter(is_active=True).order_by('order')
        context['categories'] = PositionCategory.choices
        context['statuses'] = StaffStatus.choices
        context['search_query'] = q
        context['selected_category'] = category
        context['selected_position'] = position_id
        context['selected_status'] = status
        context['selected_shift'] = shift_id
        context['selected_ordering'] = ordering
        context['can_manage_staff'] = user_has_permission(request.user, PermissionCode.STAFF_MANAGE)
        context['can_export_csv'] = user_has_permission(request.user, PermissionCode.STAFF_EXPORT)

        return context


class StaffCreateView(StaffBasePermissionMixin, View):
    """Staff creation view with personal, contact, employment and emergency details."""
    required_permission = PermissionCode.STAFF_MANAGE
    template_name = 'staff/create.html'

    def get(self, request):
        form = StaffMemberForm(user=request.user)
        return render(request, self.template_name, {'form': form})

    def post(self, request):
        form = StaffMemberForm(request.POST, user=request.user)
        duplicates = None
        acknowledged = request.POST.get('acknowledged_duplicates') == 'on'

        if form.is_valid():
            data = form.cleaned_data.copy()
            # M2M ids
            data['shifts'] = list(form.cleaned_data['shifts'].values_list('id', flat=True))
            data['specialisations'] = list(form.cleaned_data['specialisations'].values_list('id', flat=True))
            data['position_id'] = form.cleaned_data['position'].id

            try:
                staff, _ = create_staff_member(
                    data=data,
                    actor=request.user,
                    acknowledged_duplicates=acknowledged,
                    request=request
                )
                messages.success(request, f"Staff member {staff.full_name} ({staff.staff_number}) created successfully.")
                return redirect('staff:profile', pk=staff.id)
            except DuplicateStaffError as err:
                duplicates = err.duplicates
                messages.warning(request, "Potential duplicate staff members found. Please confirm acknowledgement before saving.")
            except ValidationError as err:
                form.add_error(None, err)

        return render(request, self.template_name, {
            'form': form,
            'duplicates': duplicates,
            'phone_warning': form.phone_warning if hasattr(form, 'phone_warning') else None
        })


class StaffProfileView(View):
    """Staff profile view with role-based tabs, sensitive field masking, and login management."""
    template_name = 'staff/profile.html'

    def dispatch(self, request, pk, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        staff = get_object_or_404(StaffMember.objects.select_related('position', 'user'), id=pk)
        user = request.user
        user_roles = get_user_role_codes(user)

        is_admin_or_ht = user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER])
        is_own = (staff.user_id == user.id)

        if not is_admin_or_ht:
            if RoleCode.TEACHER in user_roles and is_own:
                pass  # Teachers can view their own profile
            else:
                record_auth_event(
                    request,
                    AuthEvent.EVENT_PERMISSION_DENIED,
                    user=user,
                    details={'path': request.path, 'action': 'staff_profile_denied', 'staff_id': str(pk)}
                )
                raise PermissionDenied("You do not have permission to view this staff member profile.")

        self.staff = staff
        self.is_own = is_own
        self.is_admin = user.is_superuser or RoleCode.ADMIN in user_roles
        self.is_head_teacher = RoleCode.HEAD_TEACHER in user_roles
        return super().dispatch(request, pk, *args, **kwargs)

    def get(self, request, pk):
        staff = self.staff
        user = request.user

        # Mask national ID for Head Teacher
        display_national_id = ''
        if self.is_admin:
            display_national_id = staff.national_id_number
        elif self.is_head_teacher and staff.national_id_number:
            nid = staff.national_id_number
            display_national_id = ('*' * max(0, len(nid) - 3)) + nid[-3:]
        elif self.is_own and not self.is_head_teacher:
            nid = staff.national_id_number
            display_national_id = ('*' * max(0, len(nid) - 3)) + nid[-3:] if nid else ''

        # Sensitive field permission (internal_notes)
        show_internal_notes = self.is_admin or self.is_head_teacher
        show_emergency_contact = self.is_admin or self.is_head_teacher or self.is_own

        # Current & Historical Assignments
        ctas = ClassTeacherAssignment.objects.filter(staff=staff).select_related('section__grade_level', 'section__shift', 'section__academic_year').order_by('-start_date')
        stas = SubjectTeacherAssignment.objects.filter(staff=staff).select_related('section__grade_level', 'section__shift', 'section__academic_year', 'subject').order_by('-start_date')

        # Status History
        status_changes = StaffStatusChange.objects.filter(staff=staff).select_related('actor').order_by('-timestamp')

        # Audit / Change History (Admin & Head Teacher only)
        change_history = []
        if self.is_admin or self.is_head_teacher:
            history_qs = staff.history.select_related('history_user').order_by('-history_date')[:50]
            for h in history_qs:
                nid = h.national_id_number
                if self.is_head_teacher and nid:
                    nid = ('*' * max(0, len(nid) - 3)) + nid[-3:]
                change_history.append({
                    'record': h,
                    'masked_national_id': nid
                })

        context = {
            'staff': staff,
            'is_own': self.is_own,
            'is_admin': self.is_admin,
            'is_head_teacher': self.is_head_teacher,
            'can_manage': self.is_admin or self.is_head_teacher,
            'display_national_id': display_national_id,
            'show_internal_notes': show_internal_notes,
            'show_emergency_contact': show_emergency_contact,
            'class_teacher_assignments': ctas,
            'subject_teacher_assignments': stas,
            'status_changes': status_changes,
            'change_history': change_history,
            'roles_choices': [r for r in RoleCode.CHOICES if r[0] != RoleCode.PARENT],
            'temp_password': request.session.pop('temp_staff_password', None),
            'registered_tabs': get_registered_staff_profile_tabs(user, staff),
        }
        return render(request, self.template_name, context)


class StaffUpdateView(StaffBasePermissionMixin, View):
    """Staff edit view updating demographic, employment, and contact fields."""
    required_permission = PermissionCode.STAFF_MANAGE
    template_name = 'staff/edit.html'

    def get(self, request, pk):
        staff = get_object_or_404(StaffMember, id=pk, is_archived=False)
        form = StaffMemberForm(instance=staff, user=request.user)
        return render(request, self.template_name, {'form': form, 'staff': staff})

    def post(self, request, pk):
        staff = get_object_or_404(StaffMember, id=pk, is_archived=False)
        form = StaffMemberForm(request.POST, instance=staff, user=request.user)

        if form.is_valid():
            data = form.cleaned_data.copy()
            data['shifts'] = list(form.cleaned_data['shifts'].values_list('id', flat=True))
            data['specialisations'] = list(form.cleaned_data['specialisations'].values_list('id', flat=True))
            data['position_id'] = form.cleaned_data['position'].id

            try:
                updated = update_staff_member(staff, data, actor=request.user, request=request)
                messages.success(request, f"Staff member {updated.full_name} updated successfully.")
                return redirect('staff:profile', pk=updated.id)
            except ValidationError as err:
                form.add_error(None, err)

        return render(request, self.template_name, {
            'form': form,
            'staff': staff,
            'phone_warning': form.phone_warning if hasattr(form, 'phone_warning') else None
        })


class StaffStatusUpdateView(StaffBasePermissionMixin, View):
    """Transition staff status with reason and separation details."""
    required_permission = PermissionCode.STAFF_MANAGE

    def post(self, request, pk):
        staff = get_object_or_404(StaffMember, id=pk, is_archived=False)
        new_status = request.POST.get('new_status')
        separation_reason = request.POST.get('separation_reason') or None
        reason = request.POST.get('reason', '').strip()

        if not reason:
            messages.error(request, "Reason is required for status transitions.")
            return redirect('staff:profile', pk=staff.id)

        try:
            update_staff_status(
                staff=staff,
                new_status=new_status,
                reason=reason,
                actor=request.user,
                separation_reason=separation_reason,
                request=request
            )
            messages.success(request, f"Status updated to {new_status} for {staff.full_name}.")
        except (ValidationError, Exception) as e:
            messages.error(request, f"Status transition failed: {str(e)}")

        return redirect('staff:profile', pk=staff.id)


class ServeStaffPhotoView(View):
    """Secured private photo download view."""
    def get(self, request, pk):
        staff = get_object_or_404(StaffMember, id=pk)
        user = request.user

        if not user.is_authenticated:
            return HttpResponseForbidden("Authentication required.")

        user_roles = get_user_role_codes(user)
        is_admin_or_ht = user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER])
        is_own = (staff.user_id == user.id)

        if not (is_admin_or_ht or is_own):
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=user,
                details={'action': 'serve_staff_photo_denied', 'staff_id': str(pk)}
            )
            return HttpResponseForbidden("Access denied.")

        if not staff.photo:
            raise Http404("No photo uploaded.")

        storage = PrivateFileSystemStorage()
        try:
            resolved_photo = resolve_inside_root(storage.location, staff.photo)
        except UnsafeStoragePath:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=user,
                details={'action': 'path_traversal_prohibited', 'path': staff.photo}
            )
            return HttpResponseForbidden("Path traversal attempt prohibited.")

        if not resolved_photo.is_file():
            raise Http404("Photo file not found.")

        file_obj = resolved_photo.open('rb')
        response = FileResponse(file_obj, content_type='image/jpeg')
        response['X-Content-Type-Options'] = 'nosniff'
        response['Cache-Control'] = 'private, max-age=86400'
        return response


class UploadStaffPhotoView(StaffBasePermissionMixin, View):
    """Upload or replace staff photo via private storage pipeline."""
    required_permission = PermissionCode.STAFF_MANAGE

    def post(self, request, pk):
        staff = get_object_or_404(StaffMember, id=pk, is_archived=False)
        uploaded_file = request.FILES.get('photo')
        if not uploaded_file:
            messages.error(request, "Please choose an image file.")
            return redirect('staff:profile', pk=staff.id)

        try:
            upload_staff_photo(staff, uploaded_file, actor=request.user, request=request)
            messages.success(request, f"Photo uploaded for {staff.full_name}.")
        except Exception as e:
            messages.error(request, f"Photo upload failed: {str(e)}")

        return redirect('staff:profile', pk=staff.id)


class StaffCreateLoginView(StaffBasePermissionMixin, View):
    """Admin-only view to create login account for staff member."""
    required_permission = PermissionCode.STAFF_CREATE_LOGIN

    def post(self, request, pk):
        staff = get_object_or_404(StaffMember, id=pk, is_archived=False)
        roles = request.POST.getlist('roles')
        confirmed_user_id = request.POST.get('confirmed_user_id')

        try:
            result = create_login_for_staff(
                staff=staff,
                roles=roles,
                actor=request.user,
                confirmed_user_id=confirmed_user_id,
                request=request
            )
            if isinstance(result, tuple):
                user, temp_pwd = result
                if temp_pwd:
                    request.session['temp_staff_password'] = temp_pwd
                    messages.success(request, f"Login created for {staff.full_name}. Temporary password generated.")
                else:
                    messages.success(request, f"Existing user linked to {staff.full_name}.")
            else:
                # Phone conflict requiring explicit confirmation
                context = {
                    'staff': staff,
                    'prompt': result,
                    'roles': roles
                }
                return render(request, 'staff/_confirm_link_modal.html', context)
        except Exception as e:
            messages.error(request, f"Error creating login: {str(e)}")

        return redirect('staff:profile', pk=staff.id)


class StaffChangeRolesView(StaffBasePermissionMixin, View):
    """Admin-only view to update roles of staff login account."""
    required_permission = PermissionCode.STAFF_CREATE_LOGIN

    def post(self, request, pk):
        staff = get_object_or_404(StaffMember, id=pk, is_archived=False)
        roles = request.POST.getlist('roles')

        try:
            change_staff_roles(staff, roles, actor=request.user, request=request)
            messages.success(request, f"Updated roles for {staff.full_name}.")
        except Exception as e:
            messages.error(request, f"Failed updating roles: {str(e)}")

        return redirect('staff:profile', pk=staff.id)


class StaffDeactivateUserView(StaffBasePermissionMixin, View):
    """Admin-only view to deactivate staff login account."""
    required_permission = PermissionCode.STAFF_CREATE_LOGIN

    def post(self, request, pk):
        staff = get_object_or_404(StaffMember, id=pk, is_archived=False)
        from apps.staff.services import deactivate_user
        if staff.user:
            deactivate_user(staff.user, actor=request.user, reason="Admin deactivated login from staff profile", request=request)
            messages.success(request, f"Login deactivated for {staff.full_name}.")
        return redirect('staff:profile', pk=staff.id)


class StaffExportCSVView(StaffBasePermissionMixin, View):
    """Export staff directory to CSV with CSV-injection safety and audit logging."""
    required_permission = PermissionCode.STAFF_EXPORT

    def get(self, request):
        qs = StaffMember.objects.filter(is_archived=False).select_related('position').prefetch_related('shifts')

        # Apply directory filters
        q = request.GET.get('q', '').strip()
        category = request.GET.get('category', '').strip()
        status = request.GET.get('status', '').strip()
        if q:
            qs = qs.filter(Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(staff_number__icontains=q))
        if category:
            qs = qs.filter(position__category=category)
        if status:
            qs = qs.filter(status=status)

        def sanitize(val):
            s = str(val) if val is not None else ''
            if s and s[0] in ('=', '+', '-', '@', '\t', '\r'):
                return "'" + s
            return s

        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="staff_export_{timezone.now().strftime("%Y%m%d_%H%M%S")}.csv"'
        response['X-Content-Type-Options'] = 'nosniff'

        writer = csv.writer(response)
        # Header (No sensitive fields)
        writer.writerow([
            'Staff Number', 'First Name', 'Last Name', 'Gender',
            'Position', 'Category', 'Employment Type', 'Status',
            'Hire Date', 'Shifts', 'Phone Number', 'Email'
        ])

        count = 0
        for staff in qs:
            shifts_str = ", ".join(s.name for s in staff.shifts.all())
            writer.writerow([
                sanitize(staff.staff_number),
                sanitize(staff.first_name),
                sanitize(staff.last_name),
                sanitize(staff.get_gender_display()),
                sanitize(staff.position.title),
                sanitize(staff.position.get_category_display()),
                sanitize(staff.get_employment_type_display()),
                sanitize(staff.get_status_display()),
                sanitize(staff.hire_date.strftime('%Y-%m-%d') if staff.hire_date else ''),
                sanitize(shifts_str),
                sanitize(staff.phone_number),
                sanitize(staff.email)
            ])
            count += 1

        record_audit_event(
            request=request,
            event_type='STAFF_CSV_EXPORTED',
            actor=request.user,
            object_type='StaffMember',
            object_id=request.user.id,
            metadata={'rows_exported': count, 'query': q}
        )

        return response


class StaffAssignmentsView(StaffBasePermissionMixin, TemplateView):
    """Assignments hub: grid of sections grouped by grade & shift, workload, unassigned panels."""
    required_permission = PermissionCode.ASSIGNMENTS_VIEW
    template_name = 'staff/assignments.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        year_id = self.request.GET.get('year')

        if year_id:
            academic_year = get_object_or_404(AcademicYear, id=year_id)
        else:
            academic_year = AcademicYear.objects.filter(is_current=True).first() or AcademicYear.objects.first()

        context['selected_year'] = academic_year
        context['academic_years'] = AcademicYear.objects.all().order_by('-start_date')

        if not academic_year:
            return context

        # Sections in chosen year grouped by grade and shift
        sections = Section.objects.filter(academic_year=academic_year, is_active=True).select_related(
            'grade_level', 'shift', 'academic_year'
        ).prefetch_related(
            'class_teacher_assignments__staff',
            'subject_teacher_assignments__staff',
            'subject_teacher_assignments__subject'
        ).order_by('grade_level__order', 'shift__order', 'name')

        # Structure sections with their active class teacher and subject teachers
        grade_level_ids = {sec.grade_level_id for sec in sections}
        gl_subjects_by_grade = {}
        for gls in GradeLevelSubject.objects.filter(
            grade_level_id__in=grade_level_ids,
            subject__is_active=True
        ).select_related('subject').order_by('subject__name'):
            gl_subjects_by_grade.setdefault(gls.grade_level_id, []).append(gls)

        section_cards = []
        for sec in sections:
            active_cta = next((cta for cta in sec.class_teacher_assignments.all() if cta.is_active), None)
            active_stas = [sta for sta in sec.subject_teacher_assignments.all() if sta.is_active]

            gl_subjects = gl_subjects_by_grade.get(sec.grade_level_id, [])

            sta_map = {sta.subject_id: sta for sta in active_stas}
            subjects_info = []
            for gls in gl_subjects:
                subjects_info.append({
                    'subject': gls.subject,
                    'assignment': sta_map.get(gls.subject_id)
                })

            section_cards.append({
                'section': sec,
                'class_teacher_assignment': active_cta,
                'subjects_info': subjects_info
            })

        context['section_cards'] = section_cards
        context['missing_class_teachers'] = get_sections_without_class_teacher(academic_year)
        context['missing_subject_teachers'] = get_section_subjects_without_teacher(academic_year)
        context['workload'] = get_teacher_workload(academic_year)
        context['teachers'] = StaffMember.objects.filter(
            position__category=PositionCategory.TEACHING,
            status=StaffStatus.ACTIVE,
            is_archived=False
        ).select_related('position').prefetch_related('shifts').order_by('last_name')

        context['can_manage_assignments'] = user_has_permission(self.request.user, PermissionCode.ASSIGNMENTS_MANAGE)
        return context


class AssignClassTeacherView(StaffBasePermissionMixin, View):
    """HTMX endpoint to assign or replace class teacher."""
    required_permission = PermissionCode.ASSIGNMENTS_MANAGE

    def post(self, request):
        section_id = request.POST.get('section_id')
        staff_id = request.POST.get('staff_id')
        section = get_object_or_404(Section, id=section_id)
        staff = get_object_or_404(StaffMember, id=staff_id)

        try:
            assign_class_teacher(section, staff, actor=request.user, request=request)
            messages.success(request, f"Assigned {staff.full_name} as class teacher of {section}.")
        except Exception as e:
            messages.error(request, f"Assignment failed: {str(e)}")

        return redirect(f"{reverse('staff:assignments')}?year={section.academic_year_id}")


class AssignSubjectTeacherView(StaffBasePermissionMixin, View):
    """HTMX endpoint to assign or replace subject teacher."""
    required_permission = PermissionCode.ASSIGNMENTS_MANAGE

    def post(self, request):
        section_id = request.POST.get('section_id')
        subject_id = request.POST.get('subject_id')
        staff_id = request.POST.get('staff_id')

        section = get_object_or_404(Section, id=section_id)
        subject = get_object_or_404(Subject, id=subject_id)
        staff = get_object_or_404(StaffMember, id=staff_id)

        try:
            assign_subject_teacher(section, subject, staff, actor=request.user, request=request)
            messages.success(request, f"Assigned {staff.full_name} to teach {subject.name} in {section}.")
        except Exception as e:
            messages.error(request, f"Assignment failed: {str(e)}")

        return redirect(f"{reverse('staff:assignments')}?year={section.academic_year_id}")


class AssignAllSubjectsView(StaffBasePermissionMixin, View):
    """Primary school convenience: active class teacher teaches all grade subjects."""
    required_permission = PermissionCode.ASSIGNMENTS_MANAGE

    def post(self, request):
        section_id = request.POST.get('section_id')
        section = get_object_or_404(Section, id=section_id)

        try:
            result = assign_class_teacher_to_all_subjects(section, actor=request.user, request=request)
            created_count = len(result['created'])
            skipped_count = len(result['skipped'])
            messages.success(
                request,
                f"Assigned class teacher to {created_count} subjects in {section} (skipped {skipped_count} already assigned)."
            )
        except Exception as e:
            messages.error(request, f"Action failed: {str(e)}")

        return redirect(f"{reverse('staff:assignments')}?year={section.academic_year_id}")


class EndAssignmentView(StaffBasePermissionMixin, View):
    """End an active class or subject teacher assignment."""
    required_permission = PermissionCode.ASSIGNMENTS_MANAGE

    def post(self, request, pk):
        assignment_type = request.POST.get('type')
        reason = request.POST.get('reason', 'Administrative change').strip()

        if assignment_type == 'class':
            assignment = get_object_or_404(ClassTeacherAssignment, id=pk)
            year_id = assignment.section.academic_year_id
        else:
            assignment = get_object_or_404(SubjectTeacherAssignment, id=pk)
            year_id = assignment.section.academic_year_id

        try:
            end_assignment(assignment, actor=request.user, reason=reason, request=request)
            messages.success(request, "Assignment ended successfully.")
        except Exception as e:
            messages.error(request, f"Failed to end assignment: {str(e)}")

        return redirect(f"{reverse('staff:assignments')}?year={year_id}")


class CopyAssignmentsPreviewView(StaffBasePermissionMixin, View):
    """Preview modal for copying assignments between academic years."""
    required_permission = PermissionCode.ASSIGNMENTS_MANAGE

    def get(self, request):
        source_year_id = request.GET.get('source_year')
        target_year_id = request.GET.get('target_year')

        if not source_year_id or not target_year_id:
            return HttpResponse("Source and target academic years required.", status=400)

        source_year = get_object_or_404(AcademicYear, id=source_year_id)
        target_year = get_object_or_404(AcademicYear, id=target_year_id)

        preview = preview_and_copy_assignments(
            source_year_id=source_year.id,
            target_year_id=target_year.id,
            actor=request.user,
            confirm=False,
            request=request
        )

        return render(request, 'staff/_copy_assignments_preview_modal.html', {
            'source_year': source_year,
            'target_year': target_year,
            'class_proposals': preview['class_teacher_proposals'],
            'subject_proposals': preview['subject_teacher_proposals'],
            'unmapped_reasons': preview['unmapped_reasons'],
        })


class CopyAssignmentsConfirmView(StaffBasePermissionMixin, View):
    """Confirm execution of copying assignments between academic years."""
    required_permission = PermissionCode.ASSIGNMENTS_MANAGE

    def post(self, request):
        source_year_id = request.POST.get('source_year_id')
        target_year_id = request.POST.get('target_year_id')

        try:
            result = preview_and_copy_assignments(
                source_year_id=source_year_id,
                target_year_id=target_year_id,
                actor=request.user,
                confirm=True,
                request=request
            )
            messages.success(
                request,
                f"Successfully copied {result['class_teacher_count']} class teachers and {result['subject_teacher_count']} subject teachers."
            )
        except Exception as e:
            messages.error(request, f"Copying assignments failed: {str(e)}")

        return redirect(f"{reverse('staff:assignments')}?year={target_year_id}")


class TeacherMyClassesView(View):
    """Teacher page listing assigned classes, shifts, subjects, and student counts."""
    template_name = 'staff/my_classes.html'

    def get(self, request):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        user = request.user
        staff = get_staff_member_by_user(user)

        if not staff or staff.status != StaffStatus.ACTIVE:
            record_auth_event(
                request,
                AuthEvent.EVENT_PERMISSION_DENIED,
                user=user,
                details={'path': request.path, 'action': 'my_classes_denied'}
            )
            raise PermissionDenied("You must be an active staff member to view assigned classes.")

        current_year = AcademicYear.objects.filter(is_current=True).first()
        classes = get_teacher_classes(user, academic_year=current_year)
        today_schedule = get_teacher_today_schedule_from_registry(staff)

        return render(request, self.template_name, {
            'staff': staff,
            'classes': classes,
            'current_year': current_year,
            'today_schedule': today_schedule,
        })


class TeacherMyProfileView(View):
    """Teacher profile shortcut redirecting to their read-only staff profile."""
    def get(self, request):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        staff = get_staff_member_by_user(request.user)
        if not staff:
            messages.error(request, "No staff profile linked to your user account.")
            return redirect('core:dashboard')

        return redirect('staff:profile', pk=staff.id)
