import datetime
from django.db import transaction
from django.core.exceptions import ValidationError
from django.conf import settings
from django.utils import timezone

from apps.accounts.models import User, AuthEvent
from apps.accounts.permissions import RoleCode, user_has_any_role
from apps.accounts.services import record_auth_event
from apps.accounts.utils import normalize_phone_number
from apps.academics.models import Section, AcademicYear
from apps.students.models import (
    Student, Guardian, StudentGuardian, Enrollment, StudentStatus, EnrollmentStatus,
    StudentStatusChange, AdmissionCounter, StudentDocument, PromotionRun
)

_ROLLBACK_BLOCKERS = []


def register_rollback_blocker(blocker_func):
    """Register a callback function to check whether a promotion run can be safely rolled back."""
    if blocker_func not in _ROLLBACK_BLOCKERS:
        _ROLLBACK_BLOCKERS.append(blocker_func)


def can_rollback_promotion(promotion_run):
    """Check all registered rollback blockers."""
    for blocker in _ROLLBACK_BLOCKERS:
        is_blocked, reason = blocker(promotion_run)
        if is_blocked:
            return False, reason
    return True, ""


# Allowed Status Transitions Map
ALLOWED_STATUS_TRANSITIONS = {
    StudentStatus.APPLICANT: [StudentStatus.ACTIVE, StudentStatus.WITHDRAWN],
    StudentStatus.ACTIVE: [StudentStatus.SUSPENDED, StudentStatus.TRANSFERRED, StudentStatus.GRADUATED, StudentStatus.WITHDRAWN],
    StudentStatus.SUSPENDED: [StudentStatus.ACTIVE, StudentStatus.WITHDRAWN, StudentStatus.TRANSFERRED],
    StudentStatus.WITHDRAWN: [StudentStatus.ACTIVE],
    StudentStatus.TRANSFERRED: [StudentStatus.ACTIVE],
    StudentStatus.GRADUATED: [],
}


@transaction.atomic
def generate_admission_number(academic_year):
    """Atomic sequence generator for student admission numbers using AdmissionCounter table row locking."""
    year_val = academic_year.start_date.year if isinstance(academic_year, AcademicYear) else int(academic_year)
    
    counter, _ = AdmissionCounter.objects.select_for_update().get_or_create(year=year_val)
    counter.last_sequence += 1
    counter.save()

    fmt = getattr(settings, 'ADMISSION_NUMBER_FORMAT', "ADM-{year}-{seq:04d}")
    return fmt.format(year=year_val, seq=counter.last_sequence)


@transaction.atomic
def update_student_status(student, new_status, reason="", actor=None):
    """Update student status with transition validation, enrollment closure, and status change auditing."""
    old_status = student.status

    if old_status == new_status:
        return student

    # Validate transition map
    allowed = ALLOWED_STATUS_TRANSITIONS.get(old_status, [])
    if new_status not in allowed:
        raise ValidationError(f"Invalid status transition from {old_status} to {new_status}.")

    # Rule: To become ACTIVE, student MUST have at least 1 guardian, 1 primary contact, and 1 active enrollment
    if new_status == StudentStatus.ACTIVE:
        guardians_count = student.student_guardians.count()
        if guardians_count == 0:
            raise ValidationError("A student must have at least one linked guardian before becoming Active.")
        
        primary_count = student.student_guardians.filter(is_primary_contact=True).count()
        if primary_count != 1:
            raise ValidationError("A student must have exactly one primary contact guardian before becoming Active.")

        active_enrollment = student.enrollments.filter(status=EnrollmentStatus.ENROLLED).exists()
        if not active_enrollment:
            raise ValidationError("A student must have an active section enrollment before becoming Active.")

        # Assign admission number on final active confirmation if draft
        if not student.admission_number:
            active_enroll = student.enrollments.filter(status=EnrollmentStatus.ENROLLED).first()
            if active_enroll:
                student.admission_number = generate_admission_number(active_enroll.academic_year)

    # Rule: Transitioning to WITHDRAWN, TRANSFERRED, or GRADUATED closes active enrollment
    if new_status in [StudentStatus.WITHDRAWN, StudentStatus.TRANSFERRED, StudentStatus.GRADUATED]:
        today = timezone.now().date()
        close_enroll_status = EnrollmentStatus.WITHDRAWN if new_status != StudentStatus.GRADUATED else EnrollmentStatus.COMPLETED
        student.enrollments.filter(status=EnrollmentStatus.ENROLLED).update(
            status=close_enroll_status,
            end_date=today
        )

    student.status = new_status
    student.save()

    StudentStatusChange.objects.create(
        student=student,
        old_status=old_status,
        new_status=new_status,
        reason=reason,
        actor=actor
    )

    return student


@transaction.atomic
def enroll_student_in_section(student, section, academic_year, start_date=None, capacity_override_reason="", capacity_override_by=None):
    """Enrolls a student into a section with concurrency row-locking capacity enforcement."""
    if start_date is None:
        start_date = timezone.now().date()

    if section.academic_year_id != academic_year.id:
        raise ValidationError("Section academic year must match enrollment academic year.")

    # Concurrency capacity enforcement using row locking on Section
    locked_section = Section.objects.select_for_update().get(id=section.id)

    active_count = Enrollment.objects.filter(section=locked_section, status=EnrollmentStatus.ENROLLED).count()

    if active_count >= locked_section.capacity:
        if not capacity_override_reason or not capacity_override_by:
            raise ValidationError(
                f"Section '{locked_section.name}' is at full capacity ({locked_section.capacity}). "
                "An Admin or Head Teacher capacity override with a recorded reason is required."
            )
        # Verify approver role
        if not user_has_any_role(capacity_override_by, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]):
            raise ValidationError("Only an Admin or Head Teacher can approve a section capacity override.")

    # Create active enrollment
    enrollment = Enrollment.objects.create(
        student=student,
        academic_year=academic_year,
        section=locked_section,
        status=EnrollmentStatus.ENROLLED,
        start_date=start_date,
        capacity_override_reason=capacity_override_reason,
        capacity_override_by=capacity_override_by if capacity_override_reason else None
    )

    return enrollment


@transaction.atomic
def create_parent_account_for_guardian(guardian, actor, confirmed_user_id=None):
    """Creates or links a Parent User account for a Guardian with explicit conflict confirmation handling."""
    normalized_phone = normalize_phone_number(guardian.phone_number)

    existing_user = User.objects.filter(phone_number=normalized_phone).first()

    if existing_user and not confirmed_user_id:
        return {
            'requires_confirmation': True,
            'existing_user': existing_user,
            'message': f"A User account with phone number '{normalized_phone}' already exists for {existing_user.get_full_name}. Confirm linking?"
        }

    if existing_user and str(existing_user.id) == str(confirmed_user_id):
        # Explicit confirmation approved by Registrar/Admin
        parent_role = RoleCode.PARENT
        from apps.accounts.models import Role
        role_obj = Role.objects.get(code=parent_role)
        existing_user.roles.add(role_obj)

        guardian.user = existing_user
        guardian.save()

        record_auth_event(
            request=None,
            event_type=AuthEvent.EVENT_LOGIN_SUCCESS,
            user=actor,
            details={'action': 'link_existing_parent_account', 'guardian_id': str(guardian.id), 'user_id': str(existing_user.id)}
        )

        return {'requires_confirmation': False, 'linked_user': existing_user}

    # Create new user account
    temp_password = "TempPassword123!"
    from apps.accounts.services import create_user_account
    new_user = create_user_account(
        phone_number=normalized_phone,
        email=guardian.email,
        password=temp_password,
        first_name=guardian.full_name.split()[0],
        last_name=" ".join(guardian.full_name.split()[1:]) if " " in guardian.full_name else "Guardian",
        role_codes=[RoleCode.PARENT],
        must_change_password=True,
        is_staff=False
    )

    guardian.user = new_user
    guardian.save()

    return {'requires_confirmation': False, 'linked_user': new_user, 'temp_password': temp_password}
