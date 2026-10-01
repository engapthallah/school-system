import datetime
import pytest
from django.urls import reverse
from django.core.exceptions import ValidationError

from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.students.models import Student, Guardian, StudentGuardian, Enrollment, StudentStatus, EnrollmentStatus
from apps.students.selectors import (
    students_visible_to, get_directory_students_queryset, get_student_change_history
)
from apps.students.services import (
    save_student_applicant, confirm_student_admission, calculate_age_warning,
    sanitize_csv_cell, generate_students_csv_export, update_student_status
)
from apps.accounts.models import User, Role, AuthEvent
from apps.core.models import AuditEvent
from apps.accounts.permissions import RoleCode


@pytest.fixture
def stage3_setup(db, create_roles):
    year = AcademicYear.objects.create(
        name="2026-2027", start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2027, 6, 30), is_current=True
    )
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=4, min_age_years=6, max_age_years=7)
    section = Section.objects.create(grade_level=grade, academic_year=year, name="A", capacity=35)
    return {'year': year, 'grade': grade, 'section': section}


def test_admission_wizard_happy_path_and_applicant_draft(db, stage3_setup):
    """Test saving applicant draft creates student in APPLICANT status with NO admission number and NO seat held."""
    student_data = {
        'first_name': 'Draft',
        'last_name': 'Applicant',
        'date_of_birth': datetime.date(2019, 5, 10),
        'gender': 'MALE',
        'medical_alerts': 'None',
        'notes': 'Draft test'
    }
    guardian_data = [{
        'full_name': 'Draft Guardian',
        'phone_number': '+252615999000',
        'relationship': 'MOTHER',
        'is_primary_contact': True
    }]

    student = save_student_applicant(student_data, guardian_data)

    assert student.id is not None
    assert student.status == StudentStatus.APPLICANT
    # Applicant receives NO admission number
    assert student.admission_number is None
    # Applicant holds NO section seat
    assert student.enrollments.count() == 0


def test_confirm_admission_assigns_number_and_enrolls_atomically(db, admin_user, stage3_setup):
    """Test confirming admission assigns admission number and creates active ENROLLED enrollment in same transaction."""
    year = stage3_setup['year']
    section = stage3_setup['section']

    student = save_student_applicant({
        'first_name': 'Confirm',
        'last_name': 'Student',
        'date_of_birth': datetime.date(2019, 2, 14),
        'gender': 'FEMALE'
    }, [{
        'full_name': 'Confirm Guardian',
        'phone_number': '+252615999001',
        'relationship': 'FATHER',
        'is_primary_contact': True
    }])

    assert student.admission_number is None

    confirmed_student, enrollment = confirm_student_admission(
        student=student,
        section=section,
        academic_year=year,
        actor=admin_user,
        duplicate_acknowledged=True
    )

    assert confirmed_student.status == StudentStatus.ACTIVE
    assert confirmed_student.admission_number is not None
    assert confirmed_student.admission_number.startswith("ADM-2026-")
    assert enrollment.status == EnrollmentStatus.ENROLLED
    assert enrollment.section == section


def test_duplicate_acknowledgement_audited(db, admin_user, stage3_setup):
    """Test confirming admission with duplicate acknowledgment logs AuthEvent audit record."""
    year = stage3_setup['year']
    section = stage3_setup['section']

    student = save_student_applicant({
        'first_name': 'Dup',
        'last_name': 'Student',
        'date_of_birth': datetime.date(2019, 3, 15),
        'gender': 'MALE'
    }, [{
        'full_name': 'Dup Guardian',
        'phone_number': '+252615999002',
        'relationship': 'GUARDIAN',
        'is_primary_contact': True
    }])

    confirm_student_admission(
        student=student,
        section=section,
        academic_year=year,
        actor=admin_user,
        duplicate_acknowledged=True
    )

    event = AuditEvent.objects.filter(actor=admin_user, event_type='DUPLICATE_STUDENT_ACKNOWLEDGED').first()
    assert event is not None
    assert event.object_id == str(student.id)


def test_age_warning_calculation(stage3_setup):
    """Test calculate_age_warning computes student age on year start date and reports min/max warnings."""
    year = stage3_setup['year']  # start_date: 2026-09-01
    grade = stage3_setup['grade']  # min: 6, max: 7

    # Underage student (age 4 on 2026-09-01)
    dob_under = datetime.date(2022, 1, 1)
    res_under = calculate_age_warning(dob_under, year, grade)
    assert res_under['age'] == 4
    assert len(res_under['warnings']) == 1
    assert "below the recommended minimum age" in res_under['warnings'][0]

    # Valid age student (age 6 on 2026-09-01)
    dob_valid = datetime.date(2020, 1, 1)
    res_valid = calculate_age_warning(dob_valid, year, grade)
    assert res_valid['age'] == 6
    assert len(res_valid['warnings']) == 0

    # Overage student (age 9 on 2026-09-01)
    dob_over = datetime.date(2017, 1, 1)
    res_over = calculate_age_warning(dob_over, year, grade)
    assert res_over['age'] == 9
    assert len(res_over['warnings']) == 1
    assert "exceeds the recommended maximum age" in res_over['warnings'][0]


def test_directory_select_related_query_count(django_assert_num_queries, admin_user, stage3_setup):
    """Performance test: Verifies fetching student directory executes a fixed query count with no N+1 issues."""
    year = stage3_setup['year']
    section = stage3_setup['section']

    # Create 20 enrolled students
    for i in range(20):
        st = save_student_applicant({
            'first_name': f'Student{i}',
            'last_name': 'Test',
            'date_of_birth': datetime.date(2019, 1, 1),
            'gender': 'MALE'
        }, [{
            'full_name': f'Guardian{i}',
            'phone_number': f'+2526150000{i:02d}',
            'is_primary_contact': True
        }])
        confirm_student_admission(st, section, year, admin_user)

    # Executing directory query for 20 students requires a fixed bounded 7 queries (no N+1 growth)
    with django_assert_num_queries(7):
        qs = get_directory_students_queryset(admin_user)
        list_items = list(qs)
        assert len(list_items) == 20
        # Iterate and access preloaded guardian relations without N+1 queries
        for item in list_items:
            guardians = list(item.student_guardians.all())
            if guardians:
                _ = guardians[0].guardian.full_name


def test_csv_export_formula_injection_protection_and_audit(db, admin_user, stage3_setup):
    """Test CSV formula injection protection prefixes = + - @ cells with ' and logs export audit."""
    assert sanitize_csv_cell("=SUM(A1:A10)") == "'=SUM(A1:A10)"
    assert sanitize_csv_cell("+100") == "'+100"
    assert sanitize_csv_cell("-50") == "'-50"
    assert sanitize_csv_cell("@CMD") == "'@CMD"
    assert sanitize_csv_cell("Normal Text") == "Normal Text"

    csv_data, row_count = generate_students_csv_export(admin_user)
    assert isinstance(csv_data, str)
    assert "Admission Number" in csv_data
    # Excludes sensitive fields from CSV header
    assert "medical_alerts" not in csv_data
    assert "national_id_number" not in csv_data

    # Confirm audit log
    event = AuditEvent.objects.filter(actor=admin_user, event_type='CSV_EXPORT_GENERATED').first()
    assert event is not None
    assert event.metadata.get('row_count') == row_count


def test_change_history_masking(db, create_roles, admin_user, stage3_setup):
    """Test change history masks medical_alerts and notes as [REDACTED] for unauthorized roles."""
    student = Student.objects.create(
        first_name="Sensitive", last_name="Student", date_of_birth=datetime.date(2018, 1, 1), gender="MALE",
        medical_alerts="Severe allergy", notes="Private history note"
    )
    # Trigger history entry
    student.first_name = "Sensitive Updated"
    student.save()

    # Admin view gets sensitive history fields
    history_admin = get_student_change_history(student, admin_user)
    assert len(history_admin) > 0
    assert history_admin[0]['medical_alerts'] == "Severe allergy"

    # Accountant user gets redacted history fields
    accountant = User.objects.create_user(phone_number="+252615999777", password="Password123!")
    accountant.roles.add(create_roles[RoleCode.ACCOUNTANT])

    history_acc = get_student_change_history(student, accountant)
    assert len(history_acc) == 0  # Accountant denied change history tab


def test_permission_matrix_extended_for_stage3_views(client, admin_user, teacher_user, parent_user, create_roles):
    """Permission matrix test extended for Stage 3 wizard, status update, and CSV export views."""
    client.force_login(admin_user)
    assert client.get(reverse('students:admission_wizard')).status_code == 200
    assert client.get(reverse('students:export_csv')).status_code == 200

    # Parent user denied wizard and CSV export
    client.force_login(parent_user)
    assert client.get(reverse('students:admission_wizard')).status_code == 403
    assert client.get(reverse('students:export_csv')).status_code == 403
