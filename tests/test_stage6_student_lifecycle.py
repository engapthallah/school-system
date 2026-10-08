import pytest
from datetime import date, timedelta
from django.core.exceptions import ValidationError, PermissionDenied
from django.urls import reverse
from django.db import IntegrityError

from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.students.models import (
    Student, Guardian, StudentGuardian, Enrollment, StudentStatus,
    EnrollmentStatus, StudentLifecycleEvent, LifecycleActionType
)
from apps.students.lifecycle_services import (
    transfer_student_section,
    withdraw_student,
    transfer_out_student,
    graduate_student,
    reinstate_student,
    suspend_student,
    unsuspend_student,
    promote_student,
    repeat_student,
    LifecycleValidationError
)


@pytest.fixture
def test_setup(db):
    """Sets up academic year, grade levels (including Grade 8 final level), sections, and roles."""
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    head_role, _ = Role.objects.get_or_create(code=RoleCode.HEAD_TEACHER, defaults={'name': 'Head Teacher'})
    registrar_role, _ = Role.objects.get_or_create(code=RoleCode.REGISTRAR, defaults={'name': 'Registrar'})
    teacher_role, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})

    admin_user = User.objects.create_user(
        phone_number="+252615000001",
        email="admin@school.com",
        first_name="Admin",
        last_name="User",
        password="Password123!"
    )
    admin_user.roles.add(admin_role)

    registrar_user = User.objects.create_user(
        phone_number="+252615000002",
        email="registrar@school.com",
        first_name="Registrar",
        last_name="User",
        password="Password123!"
    )
    registrar_user.roles.add(registrar_role)

    teacher_user = User.objects.create_user(
        phone_number="+252615000003",
        email="teacher@school.com",
        first_name="Teacher",
        last_name="User",
        password="Password123!"
    )
    teacher_user.roles.add(teacher_role)

    year = AcademicYear.objects.create(
        name="2026-2027 Academic Year",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 6, 30),
        is_current=True,
        is_active=True
    )

    grade_1 = GradeLevel.objects.create(
        name="Grade 1",
        short_code="G1",
        order=1,
        is_final_level=False
    )
    grade_2 = GradeLevel.objects.create(
        name="Grade 2",
        short_code="G2",
        order=2,
        is_final_level=False
    )
    grade_3 = GradeLevel.objects.create(
        name="Grade 3",
        short_code="G3",
        order=3,
        is_final_level=False
    )
    grade_8 = GradeLevel.objects.create(
        name="Grade 8",
        short_code="G8",
        order=8,
        is_final_level=True
    )

    sec_1a = Section.objects.create(
        name="Section A",
        grade_level=grade_1,
        academic_year=year,
        capacity=35,
        is_active=True
    )
    sec_1b = Section.objects.create(
        name="Section B",
        grade_level=grade_1,
        academic_year=year,
        capacity=35,
        is_active=True
    )
    sec_2a = Section.objects.create(
        name="Section A",
        grade_level=grade_2,
        academic_year=year,
        capacity=35,
        is_active=True
    )
    sec_3a = Section.objects.create(
        name="Section A",
        grade_level=grade_3,
        academic_year=year,
        capacity=35,
        is_active=True
    )
    sec_8a = Section.objects.create(
        name="Section A",
        grade_level=grade_8,
        academic_year=year,
        capacity=35,
        is_active=True
    )

    guardian = Guardian.objects.create(
        full_name="Fatima Guardian",
        phone_number="+252615999999"
    )

    student = Student.objects.create(
        first_name="Ali",
        last_name="Jama",
        date_of_birth=date(2018, 5, 10),
        gender="MALE",
        status=StudentStatus.ACTIVE,
        admission_number="ADM-2026-0001"
    )
    StudentGuardian.objects.create(
        student=student,
        guardian=guardian,
        relationship="MOTHER",
        is_primary_contact=True
    )
    enrollment = Enrollment.objects.create(
        student=student,
        academic_year=year,
        section=sec_1a,
        status=EnrollmentStatus.ENROLLED,
        start_date=date(2026, 9, 1)
    )

    return {
        'admin': admin_user,
        'registrar': registrar_user,
        'teacher': teacher_user,
        'year': year,
        'grade_1': grade_1,
        'grade_2': grade_2,
        'grade_3': grade_3,
        'grade_8': grade_8,
        'sec_1a': sec_1a,
        'sec_1b': sec_1b,
        'sec_2a': sec_2a,
        'sec_3a': sec_3a,
        'sec_8a': sec_8a,
        'student': student,
        'enrollment': enrollment,
        'guardian': guardian
    }


def test_section_transfer_happy_path_and_traceability(test_setup):
    """Test transferring an active student between sections in the same grade level."""
    student = test_setup['student']
    sec_1b = test_setup['sec_1b']
    admin = test_setup['admin']

    new_en = transfer_student_section(
        student=student,
        target_section=sec_1b,
        effective_date=date(2026, 10, 1),
        reason="Parent requested morning shift transfer",
        actor=admin
    )

    assert new_en.section == sec_1b
    assert new_en.status == EnrollmentStatus.ENROLLED
    assert student.enrollments.filter(status=EnrollmentStatus.ENROLLED).count() == 1

    # Verify old enrollment closed
    old_en = test_setup['enrollment']
    old_en.refresh_from_db()
    assert old_en.status == EnrollmentStatus.COMPLETED
    assert old_en.end_date == date(2026, 10, 1)

    # Verify lifecycle event written
    event = StudentLifecycleEvent.objects.filter(student=student, action_type=LifecycleActionType.SECTION_TRANSFER).first()
    assert event is not None
    assert event.source_section == test_setup['sec_1a']
    assert event.target_section == sec_1b
    assert event.actor == admin


def test_section_transfer_capacity_rule(test_setup):
    """Test section transfer respects class capacity (35) unless overridden."""
    student = test_setup['student']
    sec_1b = test_setup['sec_1b']
    sec_1b.capacity = 1
    sec_1b.save()

    # Place another student in 1B to fill it up
    other = Student.objects.create(
        first_name="Hassan", last_name="Farah",
        date_of_birth=date(2018, 1, 1), gender="MALE", status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=other,
        academic_year=test_setup['year'],
        section=sec_1b,
        status=EnrollmentStatus.ENROLLED,
        start_date=date(2026, 9, 1)
    )

    with pytest.raises(LifecycleValidationError, match="full capacity"):
        transfer_student_section(
            student=student,
            target_section=sec_1b,
            reason="Transfer attempt to full section",
            actor=test_setup['registrar']
        )

    # Now override with Admin
    new_en = transfer_student_section(
        student=student,
        target_section=sec_1b,
        reason="Emergency approved transfer",
        actor=test_setup['admin'],
        capacity_override_reason="Principal approval"
    )
    assert new_en.section == sec_1b


def test_withdraw_student_closes_enrollment_and_audits(test_setup):
    """Test withdrawal transitions status to WITHDRAWN, closes enrollment, and logs history."""
    student = test_setup['student']
    registrar = test_setup['registrar']

    withdraw_student(
        student=student,
        effective_date=date(2026, 10, 5),
        reason="Family relocating to another city",
        actor=registrar
    )

    student.refresh_from_db()
    assert student.status == StudentStatus.WITHDRAWN
    assert student.enrollments.filter(status=EnrollmentStatus.ENROLLED).count() == 0

    en = test_setup['enrollment']
    en.refresh_from_db()
    assert en.status == EnrollmentStatus.WITHDRAWN
    assert en.end_date == date(2026, 10, 5)

    event = StudentLifecycleEvent.objects.filter(student=student, action_type=LifecycleActionType.WITHDRAW).first()
    assert event is not None
    assert event.actor == registrar
    assert "relocating" in event.reason


def test_graduate_student_only_at_final_level(test_setup):
    """Test graduation is only allowed from Grade 8 (is_final_level=True)."""
    student_g1 = test_setup['student']
    admin = test_setup['admin']

    # Grade 1 student cannot graduate
    with pytest.raises(LifecycleValidationError, match="only valid for final grade level"):
        graduate_student(student=student_g1, reason="Test", actor=admin)

    # Create Grade 8 student
    student_g8 = Student.objects.create(
        first_name="Amina", last_name="Warsame",
        date_of_birth=date(2011, 2, 20), gender="FEMALE", status=StudentStatus.ACTIVE
    )
    en_g8 = Enrollment.objects.create(
        student=student_g8,
        academic_year=test_setup['year'],
        section=test_setup['sec_8a'],
        status=EnrollmentStatus.ENROLLED,
        start_date=date(2026, 9, 1)
    )

    graduate_student(student=student_g8, effective_date=date(2027, 6, 25), reason="Passed final exams", actor=admin)
    student_g8.refresh_from_db()
    en_g8.refresh_from_db()

    assert student_g8.status == StudentStatus.GRADUATED
    assert en_g8.status == EnrollmentStatus.COMPLETED


def test_reinstate_withdrawn_student(test_setup):
    """Test reinstating a withdrawn student back to Active in a selected section."""
    student = test_setup['student']
    admin = test_setup['admin']

    withdraw_student(student=student, reason="Temporary leave", actor=admin)
    student.refresh_from_db()
    assert student.status == StudentStatus.WITHDRAWN

    reinstate_student(
        student=student,
        target_section=test_setup['sec_1b'],
        effective_date=date(2026, 11, 1),
        reason="Returned to school following leave",
        actor=admin
    )

    student.refresh_from_db()
    assert student.status == StudentStatus.ACTIVE
    active_en = student.enrollments.filter(status=EnrollmentStatus.ENROLLED).first()
    assert active_en.section == test_setup['sec_1b']


def test_append_only_audit_model_protection(test_setup):
    """Verify StudentLifecycleEvent prevents in-code update and deletion."""
    event = StudentLifecycleEvent.objects.create(
        student=test_setup['student'],
        action_type=LifecycleActionType.ENROLL,
        effective_date=date(2026, 9, 1),
        reason="Initial admission"
    )

    with pytest.raises(PermissionError, match="append-only and cannot be modified"):
        event.reason = "Modified reason"
        event.save()

    with pytest.raises(PermissionError, match="append-only and cannot be deleted"):
        event.delete()


def test_permission_enforcement_for_lifecycle_actions(test_setup, client):
    """Verify unauthorized roles (Teacher) cannot perform lifecycle actions."""
    teacher = test_setup['teacher']
    client.force_login(teacher)

    url = reverse('students:lifecycle_action', kwargs={'pk': test_setup['student'].id})
    resp = client.post(url, {
        'action': 'withdraw',
        'effective_date': '2026-10-10',
        'reason': 'Teacher trying to withdraw student'
    })
    assert resp.status_code == 403


def test_audit_log_and_reports_views_access(test_setup, client):
    """Verify Admin can access audit log and reports screens, Teacher is denied."""
    admin = test_setup['admin']
    teacher = test_setup['teacher']

    # Admin access
    client.force_login(admin)
    audit_resp = client.get(reverse('students:audit_log'))
    assert audit_resp.status_code == 200

    reports_resp = client.get(reverse('students:reports_hub'))
    assert reports_resp.status_code == 200

    csv_resp = client.get(reverse('students:export_audit_csv'))
    assert csv_resp.status_code == 200
    assert csv_resp['Content-Type'] == 'text/csv'

    # Teacher access denied
    client.force_login(teacher)
    assert client.get(reverse('students:audit_log')).status_code == 403
    assert client.get(reverse('students:reports_hub')).status_code == 403


def test_promote_student_service_and_progression_rules(test_setup):
    """Test individual promotion advances grade by exactly 1, rejects skips and final grade."""
    student = test_setup['student']
    sec_2a = test_setup['sec_2a']
    sec_3a = test_setup['sec_3a']
    admin = test_setup['admin']

    # Happy path: G1 to G2
    new_en = promote_student(
        student=student,
        target_section=sec_2a,
        effective_date=date(2027, 9, 1),
        reason="Year end promotion",
        actor=admin
    )
    assert new_en.section == sec_2a
    assert new_en.status == EnrollmentStatus.ENROLLED
    assert student.enrollments.filter(status=EnrollmentStatus.ENROLLED).count() == 1

    # Attempting to promote G2 directly to G4/skipped grade should fail
    grade_4 = GradeLevel.objects.create(name="Grade 4", short_code="G4", order=4)
    sec_4a = Section.objects.create(name="A", grade_level=grade_4, academic_year=test_setup['year'], capacity=35)
    with pytest.raises(LifecycleValidationError, match="Invalid grade progression"):
        promote_student(
            student=student,
            target_section=sec_4a,
            reason="Invalid skip",
            actor=admin
        )

    # Final level student cannot be promoted
    student_g8 = Student.objects.create(
        first_name="Guled", last_name="Farah",
        date_of_birth=date(2011, 1, 1), gender="MALE", status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=student_g8,
        academic_year=test_setup['year'],
        section=test_setup['sec_8a'],
        status=EnrollmentStatus.ENROLLED,
        start_date=date(2026, 9, 1)
    )
    with pytest.raises(LifecycleValidationError, match=r"[Ff]inal.*grade level"):
        promote_student(
            student=student_g8,
            target_section=sec_2a,
            reason="Illegal promo",
            actor=admin
        )


def test_repeat_student_service_validation(test_setup):
    """Test repeat re-enrolls student in the same grade level, rejects different grade."""
    student = test_setup['student']
    sec_1b = test_setup['sec_1b']
    sec_2a = test_setup['sec_2a']
    admin = test_setup['admin']

    # Repeating into higher grade is invalid
    with pytest.raises(LifecycleValidationError, match="same grade level"):
        repeat_student(
            student=student,
            target_section=sec_2a,
            reason="Invalid repeat",
            actor=admin
        )

    # Valid repeat into section in same grade
    new_en = repeat_student(
        student=student,
        target_section=sec_1b,
        effective_date=date(2027, 9, 1),
        reason="Academic remediation decision",
        actor=admin
    )
    assert new_en.section == sec_1b
    assert new_en.status == EnrollmentStatus.ENROLLED


def test_state_machine_illegal_transitions_rejected(test_setup):
    """Test state machine rejects illegal actions for student's current status."""
    student = test_setup['student']
    admin = test_setup['admin']
    sec_1b = test_setup['sec_1b']
    sec_2a = test_setup['sec_2a']

    # Withdraw Ali
    withdraw_student(student=student, reason="Relocation", actor=admin)
    student.refresh_from_db()
    assert student.status == StudentStatus.WITHDRAWN

    # Withdrawn student cannot be promoted or section transferred
    with pytest.raises(LifecycleValidationError, match="Cannot perform 'PROMOTE'"):
        promote_student(student=student, target_section=sec_2a, reason="Illegal", actor=admin)

    with pytest.raises(LifecycleValidationError, match="Cannot perform 'SECTION_TRANSFER'"):
        transfer_student_section(student=student, target_section=sec_1b, reason="Illegal", actor=admin)


def test_suspend_and_unsuspend_workflow(test_setup):
    """Test suspending and unsuspending an active student."""
    student = test_setup['student']
    admin = test_setup['admin']

    # Suspend
    suspend_student(student=student, effective_date=date(2026, 10, 15), reason="Disciplinary inquiry", actor=admin)
    student.refresh_from_db()
    assert student.status == StudentStatus.SUSPENDED

    # Active enrollment remains active but flagged
    assert student.enrollments.filter(status=EnrollmentStatus.ENROLLED).count() == 1

    # Suspended student cannot be promoted or graduated
    with pytest.raises(LifecycleValidationError, match="Cannot perform 'PROMOTE'"):
        promote_student(student=student, target_section=test_setup['sec_2a'], reason="Illegal", actor=admin)

    # Unsuspend
    unsuspend_student(student=student, effective_date=date(2026, 10, 20), reason="Reinstated after review", actor=admin)
    student.refresh_from_db()
    assert student.status == StudentStatus.ACTIVE


def test_unique_active_enrollment_database_constraint(test_setup):
    """Verify database enforces unique_active_enrollment_per_student constraint."""
    student = test_setup['student']
    sec_1b = test_setup['sec_1b']

    # Current enrollment is ENROLLED
    assert student.enrollments.filter(status=EnrollmentStatus.ENROLLED).count() == 1

    # Direct DB attempt to create second active enrollment must raise ValidationError or IntegrityError
    with pytest.raises((ValidationError, IntegrityError)):
        Enrollment.objects.create(
            student=student,
            academic_year=test_setup['year'],
            section=sec_1b,
            status=EnrollmentStatus.ENROLLED,
            start_date=date(2026, 10, 1)
        )


def test_audit_log_filtering_by_user_and_student(test_setup, client):
    """Verify audit log queryset filters by action, actor, and student query."""
    student = test_setup['student']
    admin = test_setup['admin']
    sec_1b = test_setup['sec_1b']

    transfer_student_section(
        student=student,
        target_section=sec_1b,
        reason="Filtered test action",
        actor=admin
    )

    client.force_login(admin)
    url = reverse('students:audit_log')

    # Filter by student name
    resp = client.get(url, {'student': 'Ali'})
    assert resp.status_code == 200
    assert len(resp.context['events']) >= 1

    # Filter by actor
    resp_actor = client.get(url, {'user': str(admin.id)})
    assert resp_actor.status_code == 200
    assert len(resp_actor.context['events']) >= 1

    # Filter by non-existent student query
    resp_none = client.get(url, {'student': 'NonexistentNameXYZ'})
    assert resp_none.status_code == 200
    assert len(resp_none.context['events']) == 0


def test_reports_hub_promotion_outcome_and_exports(test_setup, client):
    """Verify Reports Hub promotion outcome view, CSV export, and PDF export."""
    admin = test_setup['admin']
    client.force_login(admin)

    # Promotion Outcome tab
    resp = client.get(reverse('students:reports_hub'), {'type': 'promotion_outcome'})
    assert resp.status_code == 200
    assert 'promo_data' in resp.context

    # CSV export
    csv_resp = client.get(reverse('students:export_reports_csv'), {'type': 'promotion_outcome'})
    assert csv_resp.status_code == 200
    assert csv_resp['Content-Type'] == 'text/csv'

    # PDF export for enrollment summary
    pdf_resp = client.get(reverse('students:export_reports_pdf'), {'type': 'enrollment_summary'})
    assert pdf_resp.status_code == 200
    assert pdf_resp['Content-Type'] == 'application/pdf'

    # PDF export for departures
    pdf_dep = client.get(reverse('students:export_reports_pdf'), {'type': 'withdrawals_transfers'})
    assert pdf_dep.status_code == 200
    assert pdf_dep['Content-Type'] == 'application/pdf'

    # PDF export for promotion outcomes
    pdf_promo = client.get(reverse('students:export_reports_pdf'), {'type': 'promotion_outcome'})
    assert pdf_promo.status_code == 200
    assert pdf_promo['Content-Type'] == 'application/pdf'

