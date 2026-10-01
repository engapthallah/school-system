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
