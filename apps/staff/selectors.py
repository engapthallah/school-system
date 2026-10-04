from django.db.models import Q
from apps.staff.models import (
    Position, StaffMember, StaffStatus,
    ClassTeacherAssignment, SubjectTeacherAssignment
)


def get_active_positions():
    """Retrieve all active positions ordered by order, title."""
    return Position.objects.filter(is_active=True).order_by('order', 'title')


def get_all_positions():
    """Retrieve all positions ordered by order, title."""
    return Position.objects.all().order_by('order', 'title')


def get_staff_member_by_id(staff_id):
    """Retrieve staff member by UUID primary key or None."""
    try:
        return StaffMember.objects.select_related('position', 'user').get(pk=staff_id)
    except StaffMember.DoesNotExist:
        return None


def get_staff_member_by_user(user):
    """Retrieve staff member profile linked to the given user or None."""
    if not user or not user.is_authenticated:
        return None
    try:
        return StaffMember.objects.select_related('position').get(user=user)
    except StaffMember.DoesNotExist:
        return None


def get_assigned_section_ids_for_teacher(user, academic_year=None):
    """
    Interface selector called by apps/students scoping without importing staff models directly in views.
    Returns set of section IDs where this teacher is an active class or subject teacher.
    """
    staff = get_staff_member_by_user(user)
    if not staff or staff.status != StaffStatus.ACTIVE or staff.is_archived:
        return set()

    # Class teacher sections
    ct_qs = ClassTeacherAssignment.objects.filter(staff=staff, is_active=True)
    st_qs = SubjectTeacherAssignment.objects.filter(staff=staff, is_active=True)

    if academic_year:
        ct_qs = ct_qs.filter(section__academic_year=academic_year)
        st_qs = st_qs.filter(section__academic_year=academic_year)

    section_ids = set(ct_qs.values_list('section_id', flat=True))
    section_ids.update(st_qs.values_list('section_id', flat=True))
    return section_ids
