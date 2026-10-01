import datetime
import pytest
from django.core.exceptions import ValidationError
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.students.models import (
    Student, Guardian, StudentGuardian, Enrollment, StudentStatus, EnrollmentStatus,
    AdmissionCounter, StudentStatusChange
)
from apps.students.selectors import (
    students_visible_to, guardians_visible_to, get_student_field_allowlist,
    get_guardian_field_allowlist, can_view_documents
)
from apps.students.services import (
    generate_admission_number, update_student_status, enroll_student_in_section,
    create_parent_account_for_guardian
)
from apps.accounts.permissions import RoleCode
from apps.accounts.models import Role, User, AuthEvent
from apps.core.models import AuditEvent


@pytest.fixture
def academic_setup(db):
    year = AcademicYear.objects.create(
        name="2026-2027", start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2027, 6, 30), is_current=True
    )
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=4)
    section = Section.objects.create(grade_level=grade, academic_year=year, name="A", capacity=35)
    return {'year': year, 'grade': grade, 'section': section}


def test_admission_counter_atomic_sequence(academic_setup):
    """Test AdmissionCounter atomic sequence generator."""
    year = academic_setup['year']
    adm1 = generate_admission_number(year)
    adm2 = generate_admission_number(year)

    assert adm1 == "ADM-2026-0001"
    assert adm2 == "ADM-2026-0002"
    assert AdmissionCounter.objects.filter(year=2026).first().last_sequence == 2


def test_students_visible_to_multi_role_union(db, create_roles, academic_setup):
    """Test students_visible_to unions scoping across multiple roles held by a user."""
    # Create parent user who is also a teacher
    parent_teacher_user = User.objects.create_user(
        phone_number="+252615888001", password="Password123!", first_name="Dual", last_name="User"
    )
    parent_teacher_user.roles.add(create_roles[RoleCode.TEACHER], create_roles[RoleCode.PARENT])

    # Create 2 students: 1 linked to this parent, 1 unlinked
    student_child = Student.objects.create(
        first_name="Child", last_name="Student", date_of_birth=datetime.date(2018, 5, 10), gender="MALE", status=StudentStatus.ACTIVE
    )
    student_other = Student.objects.create(
        first_name="Other", last_name="Student", date_of_birth=datetime.date(2018, 6, 12), gender="FEMALE", status=StudentStatus.ACTIVE
    )

    guardian = Guardian.objects.create(full_name="Parent Guardian", phone_number="+252615888001", user=parent_teacher_user)
    StudentGuardian.objects.create(student=student_child, guardian=guardian, relationship="FATHER", is_primary_contact=True)

    # Scoping for Dual User (Teacher role alone gets 0, Parent role gets linked child) -> UNION returns linked child
    scoped_students = students_visible_to(parent_teacher_user)
    assert scoped_students.count() == 1
    assert scoped_students.first().id == student_child.id


def test_student_active_status_requires_guardian_primary_and_enrollment(academic_setup):
    """Test student cannot become ACTIVE without linked guardian, primary contact, and active enrollment."""
    year = academic_setup['year']
    section = academic_setup['section']

    student = Student.objects.create(
        first_name="Test", last_name="Student", date_of_birth=datetime.date(2018, 1, 1), gender="MALE", status=StudentStatus.APPLICANT
    )

    # Attempt to activate without guardian or enrollment -> Error
    with pytest.raises(ValidationError) as exc:
        update_student_status(student, StudentStatus.ACTIVE)
    assert "at least one linked guardian" in str(exc.value)

    # Link guardian without primary flag -> Error
    guardian = Guardian.objects.create(full_name="Test Guardian", phone_number="+252615777001")
    sg = StudentGuardian.objects.create(student=student, guardian=guardian, relationship="MOTHER", is_primary_contact=False)

    with pytest.raises(ValidationError) as exc:
        update_student_status(student, StudentStatus.ACTIVE)
    assert "exactly one primary contact" in str(exc.value)

    # Set primary contact flag
    sg.is_primary_contact = True
    sg.save()

    # Still missing active enrollment -> Error
    with pytest.raises(ValidationError) as exc:
        update_student_status(student, StudentStatus.ACTIVE)
    assert "active section enrollment" in str(exc.value)

    # Enroll in section
    enroll_student_in_section(student, section, year)

    # Now activate -> Success! Admission number assigned atomically.
    activated_student = update_student_status(student, StudentStatus.ACTIVE)
    assert activated_student.status == StudentStatus.ACTIVE
    assert activated_student.admission_number is not None
    assert activated_student.admission_number.startswith("ADM-2026-")


def test_withdraw_student_closes_active_enrollment(academic_setup):
    """Test transitioning student to WITHDRAWN automatically closes active enrollment."""
    year = academic_setup['year']
    section = academic_setup['section']

    student = Student.objects.create(
        first_name="Active", last_name="Student", date_of_birth=datetime.date(2018, 1, 1), gender="FEMALE", status=StudentStatus.APPLICANT
    )
    guardian = Guardian.objects.create(full_name="Guardian", phone_number="+252615777002")
    StudentGuardian.objects.create(student=student, guardian=guardian, relationship="FATHER", is_primary_contact=True)
    enroll_student_in_section(student, section, year)
    update_student_status(student, StudentStatus.ACTIVE)

    assert student.enrollments.filter(status=EnrollmentStatus.ENROLLED).count() == 1

    # Transition to WITHDRAWN
    update_student_status(student, StudentStatus.WITHDRAWN, reason="Family relocated")

    student.refresh_from_db()
    assert student.status == StudentStatus.WITHDRAWN
    assert student.enrollments.filter(status=EnrollmentStatus.ENROLLED).count() == 0
    assert student.enrollments.filter(status=EnrollmentStatus.WITHDRAWN).count() == 1
    assert student.enrollments.first().end_date is not None


def test_section_capacity_locking_override(db, create_roles, admin_user, academic_setup):
    """Test section capacity enforcement and admin capacity override."""
    year = academic_setup['year']
    grade = academic_setup['grade']

    # Section with capacity 1
    small_section = Section.objects.create(grade_level=grade, academic_year=year, name="Small", capacity=1)

    s1 = Student.objects.create(first_name="S1", last_name="Student", date_of_birth=datetime.date(2018, 1, 1), gender="MALE")
    s2 = Student.objects.create(first_name="S2", last_name="Student", date_of_birth=datetime.date(2018, 2, 2), gender="FEMALE")

    # First enrollment succeeds
    enroll_student_in_section(s1, small_section, year)

    # Second enrollment exceeds capacity (capacity 1) without override -> Raises ValidationError
    with pytest.raises(ValidationError) as exc:
        enroll_student_in_section(s2, small_section, year)
    assert "at full capacity" in str(exc.value)

    # Second enrollment with Admin capacity override -> Succeeds
    enrollment2 = enroll_student_in_section(
        s2, small_section, year,
        capacity_override_reason="Admin exception for sibling",
        capacity_override_by=admin_user
    )
    assert enrollment2.capacity_override_reason == "Admin exception for sibling"
    assert enrollment2.capacity_override_by == admin_user


def test_parent_account_creation_conflict_confirmation(db, create_roles, admin_user):
    """Test creating parent account prompts for confirmation when phone number conflicts with existing User."""
    existing_user = User.objects.create_user(
        phone_number="+252615999888", password="Password123!", first_name="Existing", last_name="User"
    )
    guardian = Guardian.objects.create(full_name="Parent Guardian", phone_number="+252615999888")

    # First call without confirmation -> Returns prompt requirement
    res1 = create_parent_account_for_guardian(guardian, admin_user)
    assert res1['requires_confirmation'] is True
    assert res1['existing_user'].id == existing_user.id

    # Second call with explicit confirmation -> Links to existing user
    res2 = create_parent_account_for_guardian(guardian, admin_user, confirmed_user_id=existing_user.id)
    assert res2['requires_confirmation'] is False
    assert res2['linked_user'].id == existing_user.id
    guardian.refresh_from_db()
    assert guardian.user == existing_user

    # Confirm AuditEvent recorded
    event = AuditEvent.objects.filter(actor=admin_user, event_type='PARENT_ACCOUNT_LINKED').first()
    assert event is not None
    assert event.object_id == str(guardian.id)


def test_db_constraint_second_primary_contact_raises_integrity_error(db):
    """Test that DB partial unique constraint prevents adding a second primary contact for a student."""
    student = Student.objects.create(first_name="Test", last_name="Student", date_of_birth=datetime.date(2018, 1, 1), gender="MALE")
    g1 = Guardian.objects.create(full_name="Guardian 1", phone_number="+252615111001")
    g2 = Guardian.objects.create(full_name="Guardian 2", phone_number="+252615111002")

    StudentGuardian.objects.create(student=student, guardian=g1, relationship="FATHER", is_primary_contact=True)

    with pytest.raises(Exception):  # IntegrityError at DB level
        StudentGuardian.objects.create(student=student, guardian=g2, relationship="MOTHER", is_primary_contact=True)


def test_db_constraint_second_active_enrollment_raises_integrity_error(academic_setup):
    """Test that DB partial unique constraint prevents having two active ENROLLED records for a student."""
    year = academic_setup['year']
    section = academic_setup['section']
    student = Student.objects.create(first_name="Test", last_name="Student", date_of_birth=datetime.date(2018, 1, 1), gender="MALE")

    Enrollment.objects.create(student=student, academic_year=year, section=section, status=EnrollmentStatus.ENROLLED, start_date=datetime.date(2026, 9, 1))

    with pytest.raises(Exception):  # IntegrityError at DB level
        Enrollment.objects.create(student=student, academic_year=year, section=section, status=EnrollmentStatus.ENROLLED, start_date=datetime.date(2026, 9, 1))


def test_db_constraint_duplicate_student_guardian_pair_raises_integrity_error(db):
    """Test that DB unique constraint prevents linking the exact same (student, guardian) pair twice."""
    student = Student.objects.create(first_name="Test", last_name="Student", date_of_birth=datetime.date(2018, 1, 1), gender="MALE")
    guardian = Guardian.objects.create(full_name="Guardian", phone_number="+252615111003")

    StudentGuardian.objects.create(student=student, guardian=guardian, relationship="FATHER", is_primary_contact=True)

    with pytest.raises(Exception):  # IntegrityError at DB level
        StudentGuardian.objects.create(student=student, guardian=guardian, relationship="FATHER", is_primary_contact=False)


def test_status_service_disallowed_transitions_rejected(db):
    """Test every disallowed status transition is rejected with ValidationError."""
    student = Student.objects.create(first_name="Test", last_name="Student", date_of_birth=datetime.date(2018, 1, 1), gender="MALE", status=StudentStatus.APPLICANT)

    # Disallowed: APPLICANT -> GRADUATED
    with pytest.raises(ValidationError) as exc:
        update_student_status(student, StudentStatus.GRADUATED)
    assert "Invalid status transition" in str(exc.value)

    # Disallowed: WITHDRAWN -> GRADUATED
    student.status = StudentStatus.WITHDRAWN
    student.save()
    with pytest.raises(ValidationError) as exc:
        update_student_status(student, StudentStatus.GRADUATED)
    assert "Invalid status transition" in str(exc.value)

    # Disallowed: GRADUATED -> ACTIVE
    student.status = StudentStatus.GRADUATED
    student.save()
    with pytest.raises(ValidationError) as exc:
        update_student_status(student, StudentStatus.ACTIVE)
    assert "Invalid status transition" in str(exc.value)


def test_capacity_override_registrar_cannot_approve(db, create_roles, academic_setup):
    """Test Registrar user cannot approve section capacity override."""
    year = academic_setup['year']
    grade = academic_setup['grade']
    section = Section.objects.create(grade_level=grade, academic_year=year, name="Full", capacity=1)

    s1 = Student.objects.create(first_name="S1", last_name="Student", date_of_birth=datetime.date(2018, 1, 1), gender="MALE")
    s2 = Student.objects.create(first_name="S2", last_name="Student", date_of_birth=datetime.date(2018, 2, 2), gender="FEMALE")
    enroll_student_in_section(s1, section, year)

    # Create Registrar user
    registrar = User.objects.create_user(phone_number="+252615999777", password="Password123!", first_name="Reg", last_name="User")
    registrar.roles.add(create_roles[RoleCode.REGISTRAR])

    with pytest.raises(ValidationError) as exc:
        enroll_student_in_section(s2, section, year, capacity_override_reason="Registrar request", capacity_override_by=registrar)
    assert "Only an Admin or Head Teacher can approve" in str(exc.value)


def test_capacity_override_head_teacher_can_approve(db, create_roles, academic_setup):
    """Test Head Teacher user can approve section capacity override."""
    year = academic_setup['year']
    grade = academic_setup['grade']
    section = Section.objects.create(grade_level=grade, academic_year=year, name="Full", capacity=1)

    s1 = Student.objects.create(first_name="S1", last_name="Student", date_of_birth=datetime.date(2018, 1, 1), gender="MALE")
    s2 = Student.objects.create(first_name="S2", last_name="Student", date_of_birth=datetime.date(2018, 2, 2), gender="FEMALE")
    enroll_student_in_section(s1, section, year)

    # Create Head Teacher user
    head_teacher = User.objects.create_user(phone_number="+252615999666", password="Password123!", first_name="Head", last_name="Teacher")
    head_teacher.roles.add(create_roles[RoleCode.HEAD_TEACHER])

    enrollment = enroll_student_in_section(s2, section, year, capacity_override_reason="Head Teacher approval", capacity_override_by=head_teacher)
    assert enrollment.capacity_override_reason == "Head Teacher approval"
    assert enrollment.capacity_override_by == head_teacher

