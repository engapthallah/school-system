import datetime
import pytest
from django.urls import reverse
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.students.models import Student, Guardian, StudentGuardian, Enrollment, StudentStatus, EnrollmentStatus
from apps.students.selectors import (
    students_visible_to, guardians_visible_to, can_view_documents,
    get_student_field_allowlist, get_guardian_field_allowlist
)
from apps.accounts.permissions import RoleCode
from apps.accounts.models import User


@pytest.fixture
def sample_data(db, create_roles):
    year = AcademicYear.objects.create(
        name="2026-2027", start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2027, 6, 30), is_current=True
    )
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=4)
    section = Section.objects.create(grade_level=grade, academic_year=year, name="A", capacity=35)
    
    student = Student.objects.create(
        first_name="Alice", last_name="Student", date_of_birth=datetime.date(2018, 5, 15), gender="FEMALE", status=StudentStatus.ACTIVE
    )
    
    # Parent user
    parent_user = User.objects.create_user(
        phone_number="+252615999111", password="Password123!", first_name="Parent", last_name="User"
    )
    parent_user.roles.add(create_roles[RoleCode.PARENT])
    
    guardian = Guardian.objects.create(full_name="Parent Guardian", phone_number="+252615999111", user=parent_user)
    StudentGuardian.objects.create(student=student, guardian=guardian, relationship="MOTHER", is_primary_contact=True)
    Enrollment.objects.create(student=student, academic_year=year, section=section, status=EnrollmentStatus.ENROLLED, start_date=datetime.date(2026, 9, 1))

    return {'year': year, 'grade': grade, 'section': section, 'student': student, 'parent_user': parent_user}


def test_permissions_matrix_every_role(client, sample_data, admin_user, teacher_user, create_roles):
    """Permission matrix test: Verify row access, document access, and endpoint security across all roles."""
    student = sample_data['student']
    section = sample_data['section']
    parent_user = sample_data['parent_user']

    # Registrar user
    registrar_user = User.objects.create_user(
        phone_number="+252615999222", password="Password123!", first_name="Reg", last_name="User"
    )
    registrar_user.roles.add(create_roles[RoleCode.REGISTRAR])

    # Accountant user
    accountant_user = User.objects.create_user(
        phone_number="+252615999333", password="Password123!", first_name="Acc", last_name="User"
    )
    accountant_user.roles.add(create_roles[RoleCode.ACCOUNTANT])

    # 1. Row Scoping Checks
    assert students_visible_to(admin_user).count() == 1
    assert students_visible_to(registrar_user).count() == 1
    assert students_visible_to(accountant_user).count() == 1
    assert students_visible_to(parent_user).count() == 1
    assert students_visible_to(teacher_user).count() == 0  # 0 in Phase 1 for Teacher

    # 2. Document Access Checks
    assert can_view_documents(admin_user, student) is True
    assert can_view_documents(registrar_user, student) is True
    assert can_view_documents(accountant_user, student) is False
    assert can_view_documents(teacher_user, student) is False
    assert can_view_documents(parent_user, student) is False

    # 3. Endpoint Access Checks
    # Directory Page
    client.force_login(admin_user)
    assert client.get(reverse('students:directory')).status_code == 200

    client.force_login(registrar_user)
    assert client.get(reverse('students:directory')).status_code == 200

    client.force_login(accountant_user)
    assert client.get(reverse('students:directory')).status_code == 200

    # Section Roster View
    client.force_login(admin_user)
    assert client.get(reverse('students:section_roster', kwargs={'pk': section.id})).status_code == 200

    client.force_login(parent_user)
    assert client.get(reverse('students:section_roster', kwargs={'pk': section.id})).status_code == 200

    # Student Profile View
    client.force_login(admin_user)
    assert client.get(reverse('students:profile', kwargs={'pk': student.id})).status_code == 200

    client.force_login(parent_user)
    assert client.get(reverse('students:profile', kwargs={'pk': student.id})).status_code == 200


def test_field_allowlists_per_role(db, create_roles):
    """Test field allowlists restrict sensitive fields per role and union across roles."""
    # Accountant user
    accountant = User.objects.create_user(phone_number="+252615999444", password="Password123!")
    accountant.roles.add(create_roles[RoleCode.ACCOUNTANT])

    student_fields_acc = get_student_field_allowlist(accountant)
    guardian_fields_acc = get_guardian_field_allowlist(accountant)

    assert "medical_alerts" not in student_fields_acc
    assert "national_id_number" not in guardian_fields_acc

    # Head Teacher user
    head_teacher = User.objects.create_user(phone_number="+252615999555", password="Password123!")
    head_teacher.roles.add(create_roles[RoleCode.HEAD_TEACHER])

    student_fields_ht = get_student_field_allowlist(head_teacher)
    guardian_fields_ht = get_guardian_field_allowlist(head_teacher)

    assert "medical_alerts" in student_fields_ht
    assert "national_id_number" not in guardian_fields_ht

    # Dual role user: Accountant + Registrar
    dual = User.objects.create_user(phone_number="+252615999666", password="Password123!")
    dual.roles.add(create_roles[RoleCode.ACCOUNTANT], create_roles[RoleCode.REGISTRAR])

    student_fields_dual = get_student_field_allowlist(dual)
    guardian_fields_dual = get_guardian_field_allowlist(dual)

    # Union applied: Registrar gets medical_alerts and national_id_number
    assert "medical_alerts" in student_fields_dual
    assert "national_id_number" in guardian_fields_dual


def test_accountant_visibility_across_statuses_and_fields(db, create_roles):
    """Test that Accountant sees all student statuses except APPLICANT, with guardian contact info, but no sensitive medical, notes, national ID or documents."""
    from apps.students.models import Student, StudentStatus, Guardian, StudentGuardian
    from apps.students.selectors import students_visible_to, get_student_field_allowlist, get_guardian_field_allowlist, can_view_documents

    import datetime
    accountant = User.objects.create_user(phone_number="+252615999888", password="Password123!")
    accountant.roles.add(create_roles[RoleCode.ACCOUNTANT])

    dob = datetime.date(2015, 1, 1)

    # Create students across all statuses
    s_applicant = Student.objects.create(first_name="App", last_name="Licant", status=StudentStatus.APPLICANT, date_of_birth=dob, gender="MALE")
    s_active = Student.objects.create(first_name="Act", last_name="Ive", status=StudentStatus.ACTIVE, date_of_birth=dob, gender="MALE")
    s_suspended = Student.objects.create(first_name="Sus", last_name="Pended", status=StudentStatus.SUSPENDED, date_of_birth=dob, gender="MALE")
    s_transferred = Student.objects.create(first_name="Trans", last_name="Ferred", status=StudentStatus.TRANSFERRED, date_of_birth=dob, gender="MALE")
    s_graduated = Student.objects.create(first_name="Grad", last_name="Uated", status=StudentStatus.GRADUATED, date_of_birth=dob, gender="MALE")
    s_withdrawn = Student.objects.create(first_name="With", last_name="Drawn", status=StudentStatus.WITHDRAWN, date_of_birth=dob, gender="MALE")
    s_archived = Student.objects.create(first_name="Arch", last_name="Ived", status=StudentStatus.ACTIVE, is_archived=True, date_of_birth=dob, gender="MALE")

    guardian = Guardian.objects.create(full_name="Parent One", phone_number="+252615111222", national_id_number="SOM-999")
    StudentGuardian.objects.create(student=s_active, guardian=guardian, relationship="FATHER", is_primary_contact=True)

    visible_ids = set(students_visible_to(accountant).values_list('id', flat=True))

    # Must see ACTIVE, SUSPENDED, TRANSFERRED, GRADUATED, WITHDRAWN
    assert s_active.id in visible_ids
    assert s_suspended.id in visible_ids
    assert s_transferred.id in visible_ids
    assert s_graduated.id in visible_ids
    assert s_withdrawn.id in visible_ids

    # Must NOT see APPLICANT or is_archived=True
    assert s_applicant.id not in visible_ids
    assert s_archived.id not in visible_ids

    # Field allowlist checks
    student_fields = get_student_field_allowlist(accountant)
    guardian_fields = get_guardian_field_allowlist(accountant)

    # Basic identity and guardian contact allowed
    assert 'first_name' in student_fields
    assert 'last_name' in student_fields
    assert 'admission_number' in student_fields
    assert 'status' in student_fields
    assert 'full_name' in guardian_fields
    assert 'phone_number' in guardian_fields
    assert 'email' in guardian_fields

    # Sensitive fields blocked
    assert 'medical_alerts' not in student_fields
    assert 'notes' not in student_fields
    assert 'national_id_number' not in guardian_fields

    # Document access denied
    assert can_view_documents(accountant, s_active) is False

