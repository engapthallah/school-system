import datetime
from django.db import transaction
from django.core.exceptions import ValidationError, PermissionDenied
from django.utils import timezone
from django.conf import settings

from apps.core.services import record_audit_event
from apps.accounts.permissions import RoleCode, user_has_any_role
from apps.academics.models import Section, AcademicYear, GradeLevel
from apps.students.models import (
    Student, Enrollment, StudentStatus, EnrollmentStatus,
    StudentStatusChange, StudentLifecycleEvent, LifecycleActionType
)
from apps.students.services import enroll_student_in_section, update_student_status


class LifecycleValidationError(ValidationError):
    """Raised when a student lifecycle transition violates business rules or integrity."""
    pass


VALID_LIFECYCLE_TRANSITIONS = {
    # Current student status -> set of allowed actions
    StudentStatus.ACTIVE: {
        LifecycleActionType.PROMOTE,
        LifecycleActionType.REPEAT,
        LifecycleActionType.SECTION_TRANSFER,
        LifecycleActionType.WITHDRAW,
        LifecycleActionType.TRANSFER_OUT,
        LifecycleActionType.GRADUATE,
        LifecycleActionType.SUSPEND,
    },
    StudentStatus.SUSPENDED: {
        LifecycleActionType.UNSUSPEND,
        LifecycleActionType.WITHDRAW,
        LifecycleActionType.TRANSFER_OUT,
        LifecycleActionType.REINSTATE,
    },
    StudentStatus.WITHDRAWN: {
        LifecycleActionType.REINSTATE,
    },
    StudentStatus.TRANSFERRED: {
        LifecycleActionType.REINSTATE,
    },
    StudentStatus.GRADUATED: set(),  # Terminal state: cannot transition to any other status
    StudentStatus.APPLICANT: {
        LifecycleActionType.ENROLL,
    },
}


def validate_lifecycle_transition(student, action_type):
    """
    Validates that the proposed lifecycle action is legal for the student's current status.
    Prevents illegal status transitions according to the state machine.
    """
    allowed = VALID_LIFECYCLE_TRANSITIONS.get(student.status, set())
    if action_type not in allowed:
        raise LifecycleValidationError(
            f"Illegal transition: Cannot perform '{action_type}' on a student with status '{student.get_status_display()}'. "
            f"Allowed actions for this status are: {list(allowed) or 'None (Terminal state)'}."
        )


def can_manage_student_lifecycle(user):
    """Checks if user has permission to perform student lifecycle actions."""
    if not user or not user.is_authenticated or not user.is_active:
        return False
    return user.is_superuser or user_has_any_role(user, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR])


def can_view_lifecycle_audit(user):
    """Checks if user has permission to view audit logs."""
    if not user or not user.is_authenticated or not user.is_active:
        return False
    return user.is_superuser or user_has_any_role(user, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR])


@transaction.atomic
def record_lifecycle_event(
    student, action_type, effective_date, reason, actor,
    source_enrollment=None, target_enrollment=None,
    source_section=None, target_section=None,
    old_status='', new_status='', metadata=None
):
    """
    Creates an immutable StudentLifecycleEvent record and a global AuditEvent.
    """
    if not reason or not str(reason).strip():
        raise LifecycleValidationError("A non-empty reason is required for every lifecycle action.")

    if not effective_date:
        effective_date = timezone.now().date()

    event = StudentLifecycleEvent.objects.create(
        student=student,
        action_type=action_type,
        effective_date=effective_date,
        reason=reason.strip(),
        actor=actor if actor and actor.is_authenticated else None,
        source_enrollment=source_enrollment,
        target_enrollment=target_enrollment,
        source_section=source_section,
        target_section=target_section,
        old_status=old_status,
        new_status=new_status,
        metadata=metadata or {}
    )

    record_audit_event(
        request=None,
        event_type=f"STUDENT_LIFECYCLE_{action_type}",
        actor=actor,
        object_type='Student',
        object_id=student.id,
        metadata={
            'lifecycle_event_id': str(event.id),
            'action_type': action_type,
            'effective_date': str(effective_date),
            'reason': reason.strip(),
            'old_status': old_status,
            'new_status': new_status,
            'source_section_id': str(source_section.id) if source_section else None,
            'target_section_id': str(target_section.id) if target_section else None,
            **(metadata or {})
        }
    )

    return event


def count_attendance_records_on_or_after(student, effective_date):
    """
    Returns the count of existing attendance records for this student on or after effective_date.
    Existing attendance records are preserved and never deleted or altered.
    """
    if not effective_date or not student:
        return 0
    from apps.attendance.models import AttendanceRecord
    return AttendanceRecord.objects.filter(
        student=student,
        session__date__gte=effective_date
    ).count()


@transaction.atomic
def transfer_student_section(
    student, target_section, effective_date=None, reason="", actor=None,
    capacity_override_reason=None
):
    """
    Transfers an active student from their current section to another section in the same grade level and academic year.
    Enforces section capacity (35 by default) and atomicity.
    """
    if not can_manage_student_lifecycle(actor):
        raise PermissionDenied("Only Admin, Head Teacher, and Registrar can transfer student sections.")

    validate_lifecycle_transition(student, LifecycleActionType.SECTION_TRANSFER)

    if student.status != StudentStatus.ACTIVE:
        raise LifecycleValidationError(f"Cannot transfer section for student with status '{student.get_status_display()}'. Student must be Active.")

    today = timezone.localdate()
    if not effective_date:
        effective_date = today

    if effective_date > today:
        raise LifecycleValidationError(f"Future effective date ({effective_date}) is not allowed (today is {today}).")

    # Find student's current active enrollment
    active_enrollment = student.enrollments.select_for_update().filter(status=EnrollmentStatus.ENROLLED).first()
    if not active_enrollment:
        raise LifecycleValidationError("Student does not have an active enrollment to transfer from.")

    if effective_date <= active_enrollment.start_date:
        raise LifecycleValidationError(
            f"Effective date ({effective_date}) must be strictly after enrollment start date ({active_enrollment.start_date}). "
            f"Cannot close an enrollment before or on its first day."
        )

    current_section = active_enrollment.section
    if current_section.id == target_section.id:
        raise LifecycleValidationError(f"Student is already enrolled in section '{target_section.name}'.")

    # Validate target section is in the same academic year and grade level
    if target_section.academic_year_id != active_enrollment.academic_year_id:
        raise LifecycleValidationError("Target section must belong to the same academic year as the current enrollment.")

    if target_section.grade_level_id != current_section.grade_level_id:
        raise LifecycleValidationError("Section transfer must be within the same grade level. Use promotion/repeat for changing grades.")

    # Concurrency capacity enforcement on target section
    locked_target_section = Section.objects.select_for_update().get(id=target_section.id)
    target_active_count = Enrollment.objects.filter(section=locked_target_section, status=EnrollmentStatus.ENROLLED).count()

    if target_active_count >= locked_target_section.capacity:
        if not capacity_override_reason:
            raise LifecycleValidationError(
                f"Target section '{locked_target_section.name}' is at full capacity ({locked_target_section.capacity}). "
                "An explicit capacity override approval is required."
            )
        if not user_has_any_role(actor, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]):
            raise LifecycleValidationError("Only an Admin or Head Teacher can approve a section capacity override.")

    # 1. Close current enrollment: end_date is the last day attended (effective_date - 1 day)
    active_enrollment.status = EnrollmentStatus.COMPLETED
    active_enrollment.end_date = effective_date - datetime.timedelta(days=1)
    active_enrollment.reason = f"Transferred to {locked_target_section.name}: {reason}"
    active_enrollment.save(update_fields=['status', 'end_date', 'reason'])

    # 2. Create new active enrollment in target section
    new_enrollment = Enrollment.objects.create(
        student=student,
        academic_year=active_enrollment.academic_year,
        section=locked_target_section,
        status=EnrollmentStatus.ENROLLED,
        start_date=effective_date,
        reason=f"Transferred from {current_section.name}: {reason}",
        capacity_override_reason=capacity_override_reason or "",
        capacity_override_by=actor if capacity_override_reason else None
    )

    # 3. Log lifecycle event
    record_lifecycle_event(
        student=student,
        action_type=LifecycleActionType.SECTION_TRANSFER,
        effective_date=effective_date,
        reason=reason,
        actor=actor,
        source_enrollment=active_enrollment,
        target_enrollment=new_enrollment,
        source_section=current_section,
        target_section=locked_target_section,
        old_status=student.status,
        new_status=student.status,
        metadata={
            'from_section': current_section.name,
            'to_section': locked_target_section.name,
            'grade': current_section.grade_level.name,
            'attendance_records_on_or_after_effective_date': count_attendance_records_on_or_after(student, effective_date),
        }
    )

    return new_enrollment


@transaction.atomic
def withdraw_student(student, effective_date=None, reason="", actor=None):
    """
    Withdraws a student from the school, closing their active enrollment and transitioning status to WITHDRAWN.
    """
    if not can_manage_student_lifecycle(actor):
        raise PermissionDenied("Only Admin, Head Teacher, and Registrar can withdraw students.")

    validate_lifecycle_transition(student, LifecycleActionType.WITHDRAW)

    if student.status in [StudentStatus.WITHDRAWN, StudentStatus.GRADUATED]:
        raise LifecycleValidationError(f"Student is already {student.get_status_display().lower()}.")

    if not reason or not str(reason).strip():
        raise LifecycleValidationError("A withdrawal reason is required.")

    today = timezone.localdate()
    if not effective_date:
        effective_date = today

    if effective_date > today:
        raise LifecycleValidationError(f"Future effective date ({effective_date}) is not allowed (today is {today}).")

    old_status = student.status
    active_enrollment = student.enrollments.select_for_update().filter(status=EnrollmentStatus.ENROLLED).first()
    source_sec = active_enrollment.section if active_enrollment else None

    if active_enrollment:
        if effective_date <= active_enrollment.start_date:
            raise LifecycleValidationError(
                f"Effective date ({effective_date}) must be strictly after enrollment start date ({active_enrollment.start_date}). "
                f"Cannot close an enrollment before or on its first day."
            )
        active_enrollment.status = EnrollmentStatus.WITHDRAWN
        active_enrollment.end_date = effective_date - datetime.timedelta(days=1)
        active_enrollment.reason = reason
        active_enrollment.save(update_fields=['status', 'end_date', 'reason'])

    student.status = StudentStatus.WITHDRAWN
    student.save(update_fields=['status'])

    StudentStatusChange.objects.create(
        student=student,
        old_status=old_status,
        new_status=StudentStatus.WITHDRAWN,
        reason=reason,
        actor=actor
    )

    record_lifecycle_event(
        student=student,
        action_type=LifecycleActionType.WITHDRAW,
        effective_date=effective_date,
        reason=reason,
        actor=actor,
        source_enrollment=active_enrollment,
        source_section=source_sec,
        old_status=old_status,
        new_status=StudentStatus.WITHDRAWN,
        metadata={
            'attendance_records_on_or_after_effective_date': count_attendance_records_on_or_after(student, effective_date),
        }
    )

    return student


@transaction.atomic
def transfer_out_student(student, destination_school="", effective_date=None, reason="", actor=None):
    """
    Marks a student as Transferred Out to another school, closing active enrollment.
    """
    if not can_manage_student_lifecycle(actor):
        raise PermissionDenied("Only Admin, Head Teacher, and Registrar can transfer out students.")

    validate_lifecycle_transition(student, LifecycleActionType.TRANSFER_OUT)

    if student.status in [StudentStatus.TRANSFERRED, StudentStatus.GRADUATED]:
        raise LifecycleValidationError(f"Student is already {student.get_status_display().lower()}.")

    if not reason or not str(reason).strip():
        raise LifecycleValidationError("A transfer-out reason is required.")

    today = timezone.localdate()
    if not effective_date:
        effective_date = today

    if effective_date > today:
        raise LifecycleValidationError(f"Future effective date ({effective_date}) is not allowed (today is {today}).")

    full_reason = f"Destination: {destination_school.strip()} | {reason.strip()}" if destination_school else reason.strip()

    old_status = student.status
    active_enrollment = student.enrollments.select_for_update().filter(status=EnrollmentStatus.ENROLLED).first()
    source_sec = active_enrollment.section if active_enrollment else None

    if active_enrollment:
        if effective_date <= active_enrollment.start_date:
            raise LifecycleValidationError(
                f"Effective date ({effective_date}) must be strictly after enrollment start date ({active_enrollment.start_date}). "
                f"Cannot close an enrollment before or on its first day."
            )
        active_enrollment.status = EnrollmentStatus.WITHDRAWN
        active_enrollment.end_date = effective_date - datetime.timedelta(days=1)
        active_enrollment.reason = full_reason
        active_enrollment.save(update_fields=['status', 'end_date', 'reason'])

    student.status = StudentStatus.TRANSFERRED
    student.save(update_fields=['status'])

    StudentStatusChange.objects.create(
        student=student,
        old_status=old_status,
        new_status=StudentStatus.TRANSFERRED,
        reason=full_reason,
        actor=actor
    )

    record_lifecycle_event(
        student=student,
        action_type=LifecycleActionType.TRANSFER_OUT,
        effective_date=effective_date,
        reason=full_reason,
        actor=actor,
        source_enrollment=active_enrollment,
        source_section=source_sec,
        old_status=old_status,
        new_status=StudentStatus.TRANSFERRED,
        metadata={
            'destination_school': destination_school,
            'attendance_records_on_or_after_effective_date': count_attendance_records_on_or_after(student, effective_date),
        }
    )

    return student


@transaction.atomic
def graduate_student(student, effective_date=None, reason="", actor=None):
    """
    Graduates a student from Grade 8 (final level), completing their enrollment and setting status to GRADUATED.
    """
    if not can_manage_student_lifecycle(actor):
        raise PermissionDenied("Only Admin, Head Teacher, and Registrar can graduate students.")

    validate_lifecycle_transition(student, LifecycleActionType.GRADUATE)

    if student.status != StudentStatus.ACTIVE:
        raise LifecycleValidationError(f"Cannot graduate student with status '{student.get_status_display()}'. Must be Active.")

    today = timezone.localdate()
    if not effective_date:
        effective_date = today

    if effective_date > today:
        raise LifecycleValidationError(f"Future effective date ({effective_date}) is not allowed (today is {today}).")

    active_enrollment = student.enrollments.select_for_update().filter(status=EnrollmentStatus.ENROLLED).first()
    if not active_enrollment:
        raise LifecycleValidationError("Student has no active enrollment to graduate from.")

    if effective_date <= active_enrollment.start_date:
        raise LifecycleValidationError(
            f"Effective date ({effective_date}) must be strictly after enrollment start date ({active_enrollment.start_date}). "
            f"Cannot close an enrollment before or on its first day."
        )

    grade_level = active_enrollment.section.grade_level
    if not grade_level.is_final_level:
        raise LifecycleValidationError(
            f"Cannot graduate student in '{grade_level.name}'. Graduation is only valid for final grade level (Grade 8)."
        )

    old_status = student.status
    active_enrollment.status = EnrollmentStatus.COMPLETED
    active_enrollment.end_date = effective_date - datetime.timedelta(days=1)
    active_enrollment.reason = reason or "Graduated Grade 8"
    active_enrollment.save(update_fields=['status', 'end_date', 'reason'])

    student.status = StudentStatus.GRADUATED
    student.save(update_fields=['status'])

    StudentStatusChange.objects.create(
        student=student,
        old_status=old_status,
        new_status=StudentStatus.GRADUATED,
        reason=reason or "Graduated Grade 8",
        actor=actor
    )

    record_lifecycle_event(
        student=student,
        action_type=LifecycleActionType.GRADUATE,
        effective_date=effective_date,
        reason=reason or "Graduated Grade 8",
        actor=actor,
        source_enrollment=active_enrollment,
        source_section=active_enrollment.section,
        old_status=old_status,
        new_status=StudentStatus.GRADUATED,
        metadata={
            'attendance_records_on_or_after_effective_date': count_attendance_records_on_or_after(student, effective_date),
        }
    )

    return student


@transaction.atomic
def reinstate_student(student, target_section, effective_date=None, reason="", actor=None, capacity_override_reason=None):
    """
    Reinstates a Withdrawn, Transferred, or Suspended student back to Active status in a designated section.
    """
    if not can_manage_student_lifecycle(actor):
        raise PermissionDenied("Only Admin, Head Teacher, and Registrar can reinstate students.")

    validate_lifecycle_transition(student, LifecycleActionType.REINSTATE)

    allowed_from_statuses = [StudentStatus.WITHDRAWN, StudentStatus.TRANSFERRED, StudentStatus.SUSPENDED]
    if student.status not in allowed_from_statuses:
        raise LifecycleValidationError(
            f"Cannot reinstate student with status '{student.get_status_display()}'. Must be Withdrawn, Transferred, or Suspended."
        )

    if not reason or not str(reason).strip():
        raise LifecycleValidationError("A reason for reinstatement is required.")

    if not effective_date:
        effective_date = timezone.now().date()

    # If currently suspended without active enrollment, or withdrawn/transferred:
    old_status = student.status
    academic_year = target_section.academic_year

    # Lock target section for capacity
    locked_section = Section.objects.select_for_update().get(id=target_section.id)
    active_count = Enrollment.objects.filter(section=locked_section, status=EnrollmentStatus.ENROLLED).count()

    if active_count >= locked_section.capacity:
        if not capacity_override_reason:
            raise LifecycleValidationError(
                f"Section '{locked_section.name}' is at full capacity ({locked_section.capacity}). "
                "Capacity override approval required."
            )
        if not user_has_any_role(actor, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]):
            raise LifecycleValidationError("Only Admin or Head Teacher can approve capacity override.")

    # Create active enrollment
    new_enrollment = Enrollment.objects.create(
        student=student,
        academic_year=academic_year,
        section=locked_section,
        status=EnrollmentStatus.ENROLLED,
        start_date=effective_date,
        reason=f"Reinstatement: {reason.strip()}",
        capacity_override_reason=capacity_override_reason or "",
        capacity_override_by=actor if capacity_override_reason else None
    )

    student.status = StudentStatus.ACTIVE
    student.save(update_fields=['status'])

    StudentStatusChange.objects.create(
        student=student,
        old_status=old_status,
        new_status=StudentStatus.ACTIVE,
        reason=reason.strip(),
        actor=actor
    )

    record_lifecycle_event(
        student=student,
        action_type=LifecycleActionType.REINSTATE,
        effective_date=effective_date,
        reason=reason.strip(),
        actor=actor,
        target_enrollment=new_enrollment,
        target_section=locked_section,
        old_status=old_status,
        new_status=StudentStatus.ACTIVE,
    )

    return student


@transaction.atomic
def suspend_student(student, effective_date=None, reason="", actor=None):
    """
    Suspends a currently active student. The active enrollment is retained or paused.
    """
    if not can_manage_student_lifecycle(actor):
        raise PermissionDenied("Only Admin, Head Teacher, and Registrar can suspend students.")

    validate_lifecycle_transition(student, LifecycleActionType.SUSPEND)

    if student.status != StudentStatus.ACTIVE:
        raise LifecycleValidationError("Only active students can be suspended.")

    if not reason or not str(reason).strip():
        raise LifecycleValidationError("A reason for suspension is required.")

    if not effective_date:
        effective_date = timezone.now().date()

    old_status = student.status
    active_enrollment = student.enrollments.filter(status=EnrollmentStatus.ENROLLED).first()

    student.status = StudentStatus.SUSPENDED
    student.save(update_fields=['status'])

    StudentStatusChange.objects.create(
        student=student,
        old_status=old_status,
        new_status=StudentStatus.SUSPENDED,
        reason=reason.strip(),
        actor=actor
    )

    record_lifecycle_event(
        student=student,
        action_type=LifecycleActionType.SUSPEND,
        effective_date=effective_date,
        reason=reason.strip(),
        actor=actor,
        source_enrollment=active_enrollment,
        source_section=active_enrollment.section if active_enrollment else None,
        old_status=old_status,
        new_status=StudentStatus.SUSPENDED,
    )

    return student


@transaction.atomic
def unsuspend_student(student, effective_date=None, reason="", actor=None):
    """
    Returns a suspended student back to Active status.
    """
    if not can_manage_student_lifecycle(actor):
        raise PermissionDenied("Only Admin, Head Teacher, and Registrar can unsuspend students.")

    validate_lifecycle_transition(student, LifecycleActionType.UNSUSPEND)

    if student.status != StudentStatus.SUSPENDED:
        raise LifecycleValidationError("Only suspended students can be unsuspended.")

    if not reason or not str(reason).strip():
        raise LifecycleValidationError("A reason is required.")

    if not effective_date:
        effective_date = timezone.now().date()

    old_status = student.status
    active_enrollment = student.enrollments.filter(status=EnrollmentStatus.ENROLLED).first()

    student.status = StudentStatus.ACTIVE
    student.save(update_fields=['status'])

    StudentStatusChange.objects.create(
        student=student,
        old_status=old_status,
        new_status=StudentStatus.ACTIVE,
        reason=reason.strip(),
        actor=actor
    )

    record_lifecycle_event(
        student=student,
        action_type=LifecycleActionType.UNSUSPEND,
        effective_date=effective_date,
        reason=reason.strip(),
        actor=actor,
        source_enrollment=active_enrollment,
        source_section=active_enrollment.section if active_enrollment else None,
        old_status=old_status,
        new_status=StudentStatus.ACTIVE,
    )

    return student


@transaction.atomic
def promote_student(
    student, target_section, effective_date=None, reason="", actor=None,
    capacity_override_reason=None
):
    """
    Promotes an individual active student to a section in the next grade level.
    Enforces grade progression rules, class capacity (35), atomicity, and governance audit trail.
    """
    if not can_manage_student_lifecycle(actor):
        raise PermissionDenied("Only Admin, Head Teacher, and Registrar can promote students.")

    validate_lifecycle_transition(student, LifecycleActionType.PROMOTE)

    if not reason or not str(reason).strip():
        raise LifecycleValidationError("A reason for promotion is required.")

    if not effective_date:
        effective_date = timezone.now().date()

    # Find active enrollment
    active_enrollment = student.enrollments.select_for_update().filter(status=EnrollmentStatus.ENROLLED).first()
    if not active_enrollment:
        raise LifecycleValidationError("Student does not have an active enrollment to promote from.")

    current_grade = active_enrollment.section.grade_level
    if current_grade.is_final_level:
        raise LifecycleValidationError(
            f"Student is in final grade level '{current_grade.name}'. Final-level students must be graduated, not promoted."
        )

    # Validate target section grade level is immediate next grade level
    target_grade = target_section.grade_level
    if target_grade.order != current_grade.order + 1:
        raise LifecycleValidationError(
            f"Invalid grade progression: Promotion must advance to the immediate next grade level. "
            f"Current: '{current_grade.name}' (order {current_grade.order}), Target: '{target_grade.name}' (order {target_grade.order})."
        )

    # Check capacity (35)
    locked_target = Section.objects.select_for_update().get(id=target_section.id)
    active_count = Enrollment.objects.filter(section=locked_target, status=EnrollmentStatus.ENROLLED).count()
    if active_count >= locked_target.capacity:
        if not capacity_override_reason:
            raise LifecycleValidationError(
                f"Target section '{locked_target.name}' is at full capacity ({locked_target.capacity}). Capacity override required."
            )
        if not user_has_any_role(actor, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]):
            raise LifecycleValidationError("Only Admin or Head Teacher can approve capacity override.")

    # 1. Close active enrollment
    active_enrollment.status = EnrollmentStatus.COMPLETED
    active_enrollment.end_date = active_enrollment.academic_year.end_date
    active_enrollment.reason = f"Promoted to {target_grade.name} - {locked_target.name}: {reason.strip()}"
    active_enrollment.save(update_fields=['status', 'end_date', 'reason'])

    # 2. Create new active enrollment
    new_enrollment = Enrollment.objects.create(
        student=student,
        academic_year=locked_target.academic_year,
        section=locked_target,
        status=EnrollmentStatus.ENROLLED,
        start_date=effective_date,
        reason=f"Promoted from {current_grade.name}: {reason.strip()}",
        capacity_override_reason=capacity_override_reason or "",
        capacity_override_by=actor if capacity_override_reason else None
    )

    # 3. Write lifecycle event
    record_lifecycle_event(
        student=student,
        action_type=LifecycleActionType.PROMOTE,
        effective_date=effective_date,
        reason=reason.strip(),
        actor=actor,
        source_enrollment=active_enrollment,
        target_enrollment=new_enrollment,
        source_section=active_enrollment.section,
        target_section=locked_target,
        old_status=student.status,
        new_status=student.status,
        metadata={
            'from_grade': current_grade.name,
            'to_grade': target_grade.name,
            'to_section': locked_target.name
        }
    )

    return new_enrollment


@transaction.atomic
def repeat_student(
    student, target_section, effective_date=None, reason="", actor=None,
    capacity_override_reason=None
):
    """
    Retains an individual active student to repeat their current grade level.
    Enforces grade retention rules, class capacity (35), atomicity, and governance audit trail.
    """
    if not can_manage_student_lifecycle(actor):
        raise PermissionDenied("Only Admin, Head Teacher, and Registrar can repeat student grades.")

    validate_lifecycle_transition(student, LifecycleActionType.REPEAT)

    if not reason or not str(reason).strip():
        raise LifecycleValidationError("A reason for repeating grade is required.")

    if not effective_date:
        effective_date = timezone.now().date()

    # Find active enrollment
    active_enrollment = student.enrollments.select_for_update().filter(status=EnrollmentStatus.ENROLLED).first()
    if not active_enrollment:
        raise LifecycleValidationError("Student does not have an active enrollment to repeat from.")

    current_grade = active_enrollment.section.grade_level
    target_grade = target_section.grade_level
    if target_grade.id != current_grade.id:
        raise LifecycleValidationError(
            f"Repeating must be in the same grade level ('{current_grade.name}'). Target section belongs to '{target_grade.name}'."
        )

    # Check capacity (35)
    locked_target = Section.objects.select_for_update().get(id=target_section.id)
    active_count = Enrollment.objects.filter(section=locked_target, status=EnrollmentStatus.ENROLLED).count()
    if active_count >= locked_target.capacity:
        if not capacity_override_reason:
            raise LifecycleValidationError(
                f"Target section '{locked_target.name}' is at full capacity ({locked_target.capacity}). Capacity override required."
            )
        if not user_has_any_role(actor, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]):
            raise LifecycleValidationError("Only Admin or Head Teacher can approve capacity override.")

    # 1. Close active enrollment as REPEATED
    active_enrollment.status = EnrollmentStatus.REPEATED
    active_enrollment.end_date = effective_date
    active_enrollment.reason = f"Repeating in {target_grade.name} - {locked_target.name}: {reason.strip()}"
    active_enrollment.save(update_fields=['status', 'end_date', 'reason'])

    # 2. Create new active enrollment
    new_enrollment = Enrollment.objects.create(
        student=student,
        academic_year=locked_target.academic_year,
        section=locked_target,
        status=EnrollmentStatus.ENROLLED,
        start_date=effective_date,
        reason=f"Repeating grade {current_grade.name}: {reason.strip()}",
        capacity_override_reason=capacity_override_reason or "",
        capacity_override_by=actor if capacity_override_reason else None
    )

    # 3. Write lifecycle event
    record_lifecycle_event(
        student=student,
        action_type=LifecycleActionType.REPEAT,
        effective_date=effective_date,
        reason=reason.strip(),
        actor=actor,
        source_enrollment=active_enrollment,
        target_enrollment=new_enrollment,
        source_section=active_enrollment.section,
        target_section=locked_target,
        old_status=student.status,
        new_status=student.status,
        metadata={
            'grade': current_grade.name,
            'to_section': locked_target.name
        }
    )

    return new_enrollment
