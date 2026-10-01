import operator
from functools import reduce
from django.db.models import Q
from apps.accounts.permissions import RoleCode, user_has_any_role
from apps.students.models import Student, Guardian, StudentDocument


def students_visible_to(user):
    """Row-level scoping selector for Student records combining all assigned user roles via UNION of Q objects."""
    if not user or not user.is_authenticated or not user.is_active:
        return Student.objects.none()

    q_list = []
    user_roles = set(user.roles.values_list('code', flat=True)) if hasattr(user, 'roles') else set()
    
    if user.is_superuser or RoleCode.ADMIN in user_roles or RoleCode.HEAD_TEACHER in user_roles:
        q_list.append(Q(is_archived=False))

    if RoleCode.REGISTRAR in user_roles:
        q_list.append(Q(is_archived=False))

    if RoleCode.ACCOUNTANT in user_roles:
        q_list.append(Q(is_archived=False, status__in=['ACTIVE', 'GRADUATED', 'WITHDRAWN']))

    if RoleCode.PARENT in user_roles:
        # Verified relation path for Parent scope: student_guardians -> guardian -> user
        q_list.append(Q(is_archived=False, student_guardians__guardian__user=user))

    # Note: TEACHER role receives 0 students in Phase 1 (Class assignment scoping arrives in Phase 2)
    
    if not q_list:
        return Student.objects.none()

    combined_q = reduce(operator.or_, q_list)
    return Student.objects.filter(combined_q).distinct()


def guardians_visible_to(user):
    """Row-level scoping selector for Guardian records combining all assigned user roles via UNION of Q objects."""
    if not user or not user.is_authenticated or not user.is_active:
        return Guardian.objects.none()

    q_list = []
    user_roles = set(user.roles.values_list('code', flat=True)) if hasattr(user, 'roles') else set()

    if user.is_superuser or RoleCode.ADMIN in user_roles or RoleCode.HEAD_TEACHER in user_roles or RoleCode.REGISTRAR in user_roles or RoleCode.ACCOUNTANT in user_roles:
        q_list.append(Q(id__isnull=False))

    if RoleCode.PARENT in user_roles:
        q_list.append(Q(user=user))

    if not q_list:
        return Guardian.objects.none()

    combined_q = reduce(operator.or_, q_list)
    return Guardian.objects.filter(combined_q).distinct()


def get_student_field_allowlist(user):
    """Field-level scoping allowlist for Student model attributes."""
    if not user or not user.is_authenticated:
        return []

    base_fields = [
        'id', 'admission_number', 'first_name', 'middle_name', 'last_name',
        'preferred_name', 'date_of_birth', 'gender', 'photo', 'home_address',
        'previous_school', 'admission_date', 'status', 'is_archived', 'created_at', 'updated_at'
    ]

    sensitive_fields = ['medical_alerts', 'notes']

    if user.is_superuser or user_has_any_role(user, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]):
        return base_fields + sensitive_fields

    return base_fields


def get_guardian_field_allowlist(user):
    """Field-level scoping allowlist for Guardian model attributes."""
    if not user or not user.is_authenticated:
        return []

    base_fields = [
        'id', 'full_name', 'phone_number', 'alternate_phone', 'email',
        'occupation', 'address', 'user', 'created_at', 'updated_at'
    ]

    sensitive_fields = ['national_id_number']

    if user.is_superuser or user_has_any_role(user, [RoleCode.ADMIN, RoleCode.REGISTRAR]):
        return base_fields + sensitive_fields

    return base_fields


def can_view_documents(user, student=None):
    """Dedicated document authorization selector. Denies Accountant, Teacher, and Parent."""
    if not user or not user.is_authenticated or not user.is_active:
        return False

    if user.is_superuser or user_has_any_role(user, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]):
        return True

    return False


def check_duplicate_students(first_name, last_name, date_of_birth, guardian_phone=None):
    """Checks for duplicate student candidates by matching name + DOB or guardian phone."""
    candidates = []
    
    # Check exact name + DOB match
    exact_matches = Student.objects.filter(
        first_name__iexact=first_name.strip(),
        last_name__iexact=last_name.strip(),
        date_of_birth=date_of_birth
    )
    for st in exact_matches:
        candidates.append({'student': st, 'reason': 'Matching first name, last name, and date of birth'})

    # Check guardian phone match with similar first name
    if guardian_phone:
        from apps.accounts.utils import normalize_phone_number
        norm_phone = normalize_phone_number(guardian_phone)
        phone_matches = Student.objects.filter(
            student_guardians__guardian__phone_number=norm_phone,
            first_name__iexact=first_name.strip()
        ).distinct()
        for st in phone_matches:
            if not any(c['student'].id == st.id for c in candidates):
                candidates.append({'student': st, 'reason': f"Guardian phone '{norm_phone}' already linked to similar student name '{st.get_full_name()}'"})

    return candidates


def search_existing_guardians(query_text):
    """Searches existing Guardians by name or normalized phone for linking siblings."""
    if not query_text or len(query_text.strip()) < 2:
        return Guardian.objects.none()
    
    q = query_text.strip()
    return Guardian.objects.filter(
        Q(full_name__icontains=q) | Q(phone_number__icontains=q)
    )[:10]


def get_directory_students_queryset(user, search_query='', grade_id=None, section_id=None, status=None, year_id=None):
    """Optimized queryset for student directory with select_related/prefetch_related to prevent N+1 queries."""
    qs = students_visible_to(user)
    
    if search_query:
        from apps.accounts.utils import normalize_phone_number
        q_norm = search_query.strip()
        qs = qs.filter(
            Q(first_name__icontains=q_norm) |
            Q(last_name__icontains=q_norm) |
            Q(admission_number__icontains=q_norm) |
            Q(student_guardians__guardian__phone_number__icontains=q_norm)
        )

    if grade_id:
        qs = qs.filter(enrollments__section__grade_level_id=grade_id, enrollments__status='ENROLLED')

    if section_id:
        qs = qs.filter(enrollments__section_id=section_id, enrollments__status='ENROLLED')

    if status:
        qs = qs.filter(status=status)

    if year_id:
        qs = qs.filter(enrollments__academic_year_id=year_id)

    return qs.prefetch_related('enrollments__section__grade_level', 'student_guardians__guardian').distinct()


def get_student_change_history(student, user):
    """Returns change history records for a student with sensitive fields masked for unauthorized roles."""
    user_roles = set(user.roles.values_list('code', flat=True)) if hasattr(user, 'roles') else set()
    can_view_history = user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR])
    
    if not can_view_history:
        return []

    history_records = student.history.all().order_by('-history_date')
    masked_history = []
    
    student_allowlist = get_student_field_allowlist(user)
    guardian_allowlist = get_guardian_field_allowlist(user)

    for record in history_records:
        rec_data = {
            'history_id': record.history_id,
            'history_date': record.history_date,
            'history_type': record.history_type,
            'history_user': record.history_user,
            'status': record.status,
            'first_name': record.first_name,
            'last_name': record.last_name,
            'admission_number': record.admission_number,
        }
        # Mask medical_alerts & notes if not in allowlist
        if 'medical_alerts' in student_allowlist:
            rec_data['medical_alerts'] = record.medical_alerts
        else:
            rec_data['medical_alerts'] = '[REDACTED]'

        if 'notes' in student_allowlist:
            rec_data['notes'] = record.notes
        else:
            rec_data['notes'] = '[REDACTED]'

        masked_history.append(rec_data)

    return masked_history

