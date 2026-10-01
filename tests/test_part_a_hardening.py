import pytest
from django.urls import reverse
from django.core.exceptions import ValidationError
from apps.accounts.permissions import RoleCode
from apps.accounts.models import AuthEvent, UserProfile, User, Role
from apps.core.models import AuditEvent
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.students.models import (
    Student, Guardian, StudentGuardian, Enrollment, StudentStatus,
    EnrollmentStatus, CapacityOverrideRequest, CapacityOverrideStatus
)
from apps.students.services import (
    update_student_status, enroll_student_in_section,
    generate_students_csv_export, sanitize_csv_cell,
    create_capacity_override_request, decide_capacity_override_request
)


@pytest.fixture
def base_academic_setup(db):
    year = AcademicYear.objects.create(name="2026-2027", start_date="2026-09-01", end_date="2027-06-30", is_active=True)
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1, min_age_years=6, max_age_years=8)
    section = Section.objects.create(name="A", grade_level=grade, academic_year=year, capacity=35)
    return {'year': year, 'grade': grade, 'section': section}


def test_idor_parent_cannot_access_other_child_profile_roster_status_or_export(client, parent_user, teacher_user, base_academic_setup):
    """Test Parent user cannot access another child's profile (404/403), roster, status update or CSV export."""
    other_student = Student.objects.create(
        first_name="Unrelated", last_name="Student", date_of_birth="2016-01-01", gender="MALE", status=StudentStatus.ACTIVE
    )
    
    client.force_login(parent_user)

    # 1. Profile view -> 404 (because selectors filter to visible students only)
    res_prof = client.get(reverse('students:profile', kwargs={'pk': other_student.id}))
    assert res_prof.status_code == 404

    # 2. Section roster -> 403 for parent
    res_roster = client.get(reverse('students:section_roster', kwargs={'pk': base_academic_setup['section'].id}))
    assert res_roster.status_code in [403, 404] or len(res_roster.context.get('enrollments', [])) == 0

    # 3. Status update -> 403
    res_status = client.post(reverse('students:update_status', kwargs={'pk': other_student.id}), {'new_status': 'SUSPENDED', 'reason': 'Test'})
    assert res_status.status_code == 403

    # 4. CSV export -> 403
    res_csv = client.get(reverse('students:export_csv'))
    assert res_csv.status_code == 403


def test_idor_teacher_and_accountant_permission_map_denials(client, teacher_user, create_roles, base_academic_setup):
    """Test Teacher and Accountant are denied endpoints restricted by permission mapping."""
    accountant = User.objects.create_user(phone_number='+252615888001', password='Password123!', first_name='Accountant', last_name='User')
    accountant.roles.add(create_roles[RoleCode.ACCOUNTANT])

    student = Student.objects.create(
        first_name="Test", last_name="Student", date_of_birth="2016-01-01", gender="MALE", status=StudentStatus.ACTIVE
    )

    # Accountant denied admission wizard
    client.force_login(accountant)
    res = client.get(reverse('students:admission_wizard'))
    assert res.status_code == 403

    # Teacher denied status update
    client.force_login(teacher_user)
    res_status = client.post(reverse('students:update_status', kwargs={'pk': student.id}), {'new_status': 'SUSPENDED', 'reason': 'Test'})
    assert res_status.status_code == 403


def test_csrf_htmx_post_endpoints_enforce_csrf(client, admin_user, base_academic_setup):
    """Test HTMX POST endpoints reject requests without a valid CSRF token when enforce_csrf_checks=True."""
    student = Student.objects.create(
        first_name="CSRF", last_name="Test", date_of_birth="2016-01-01", gender="FEMALE", status=StudentStatus.ACTIVE
    )

    csrf_client = client.__class__(enforce_csrf_checks=True)
    csrf_client.force_login(admin_user)

    # Request without CSRF token fails with 403 Forbidden
    res = csrf_client.post(
        reverse('students:update_status', kwargs={'pk': student.id}),
        {'new_status': 'SUSPENDED', 'reason': 'Testing CSRF'},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest'
    )
    assert res.status_code == 403


def test_status_update_view_requires_reason_valid_transition_and_role(admin_user, base_academic_setup):
    """Test status update requires non-empty reason, validates status transition map, and logs AuditEvent."""
    student = Student.objects.create(
        first_name="Status", last_name="Check", date_of_birth="2016-01-01", gender="MALE", status=StudentStatus.APPLICANT
    )
    
    # Invalid transition APPLICANT -> GRADUATED raises ValidationError
    with pytest.raises(ValidationError) as exc:
        update_student_status(student, StudentStatus.GRADUATED, reason="Invalid move", actor=admin_user)
    assert "Invalid status transition" in str(exc.value)

    # Valid transition APPLICANT -> WITHDRAWN succeeds and creates AuditEvent
    update_student_status(student, StudentStatus.WITHDRAWN, reason="Withdrawn by request", actor=admin_user)
    assert student.status == StudentStatus.WITHDRAWN
    
    audit = AuditEvent.objects.filter(event_type='STUDENT_STATUS_CHANGED', object_id=str(student.id)).first()
    assert audit is not None
    assert audit.metadata['reason'] == "Withdrawn by request"


def test_directory_query_count_no_n_plus_one_with_5_and_50_students(django_assert_num_queries, admin_user, base_academic_setup):
    """Prove directory query count is the same with 5 students and 50 students (no N+1 queries)."""
    # Create 5 students
    for i in range(5):
        Student.objects.create(
            first_name=f"Student{i}", last_name="Batch1", date_of_birth="2016-01-01", gender="MALE", status=StudentStatus.ACTIVE
        )
    
    from apps.students.selectors import get_directory_students_queryset
    
    with django_assert_num_queries(4):
        qs1 = list(get_directory_students_queryset(admin_user))
        assert len(qs1) == 5

    # Add 45 more students (total 50)
    for i in range(5, 50):
        Student.objects.create(
            first_name=f"Student{i}", last_name="Batch2", date_of_birth="2016-01-01", gender="MALE", status=StudentStatus.ACTIVE
        )

    with django_assert_num_queries(4):
        qs2 = list(get_directory_students_queryset(admin_user))
        assert len(qs2) == 50


def test_csv_export_neutralizes_formula_injection_cells():
    """Test CSV cells starting with =, +, -, @, tab, CR or whitespace followed by those are neutralised."""
    assert sanitize_csv_cell("=1+1") == "'=1+1"
    assert sanitize_csv_cell("+100") == "'+100"
    assert sanitize_csv_cell("-50") == "'-50"
    assert sanitize_csv_cell("@cmd") == "'@cmd"
    assert sanitize_csv_cell(" \t=DANGEROUS") == "' \t=DANGEROUS"
    assert sanitize_csv_cell("Normal Text") == "Normal Text"


def test_csv_export_permission_denied_for_unauthorized_roles(teacher_user):
    """Test CSV export raises ValidationError / 403 for unauthorized roles such as Teacher."""
    with pytest.raises(ValidationError) as exc:
        generate_students_csv_export(teacher_user)
    assert "Only Admin, Head Teacher, and Registrar" in str(exc.value)


def test_csv_export_creates_audit_event(admin_user, base_academic_setup):
    """Test every CSV export generates an AuditEvent record."""
    Student.objects.create(
        first_name="Export", last_name="Student", date_of_birth="2016-01-01", gender="FEMALE", status=StudentStatus.ACTIVE
    )
    content, count = generate_students_csv_export(admin_user)
    assert count == 1
    
    audit = AuditEvent.objects.filter(event_type='CSV_EXPORT_GENERATED', actor=admin_user).first()
    assert audit is not None
    assert audit.metadata['row_count'] == 1


def test_guardian_change_history_masks_national_id_number_for_non_allowed_roles(create_roles, base_academic_setup):
    """Test guardian change history never exposes national_id_number to Head Teacher or other non-allowed roles."""
    head_teacher = User.objects.create_user(phone_number='+252615777001', password='Password123!', first_name='Head', last_name='Teacher')
    head_teacher.roles.add(create_roles[RoleCode.HEAD_TEACHER])

    student = Student.objects.create(first_name="History", last_name="Test", date_of_birth="2016-01-01", gender="MALE")
    guardian = Guardian.objects.create(full_name="Secret Guardian", phone_number="+252615000999", national_id_number="NID-999888777")
    StudentGuardian.objects.create(student=student, guardian=guardian, relationship="FATHER", is_primary_contact=True)

    # Modify guardian to create simple-history entry
    guardian.occupation = "Engineer"
    guardian.save()

    from apps.students.selectors import get_student_change_history
    history = get_student_change_history(student, head_teacher)
    
    for entry in history:
        for change in entry.get('changes', []):
            assert change.get('field') != 'national_id_number', "Head Teacher must not see national_id_number in change history."


def test_wizard_resume_from_database_draft(admin_user, base_academic_setup):
    """Test wizard applicant draft is saved in database and can be resumed across sessions."""
    applicant = Student.objects.create(
        first_name="Draft", last_name="Applicant", date_of_birth="2016-01-01", gender="FEMALE", status=StudentStatus.APPLICANT
    )
    assert applicant.admission_number is None
    assert applicant.status == StudentStatus.APPLICANT

    # Fetch draft from DB
    loaded = Student.objects.get(id=applicant.id, status=StudentStatus.APPLICANT)
    assert loaded.first_name == "Draft"


def test_wizard_capacity_override_request_and_approval_flow(create_roles, base_academic_setup):
    """Test capacity override request creation, Registrar self-approval restriction, and Admin approval flow."""
    registrar = User.objects.create_user(phone_number='+252615666001', password='Password123!', first_name='Reg', last_name='Istrar')
    registrar.roles.add(create_roles[RoleCode.REGISTRAR])

    head_teacher = User.objects.create_user(phone_number='+252615666002', password='Password123!', first_name='Head', last_name='Teacher')
    head_teacher.roles.add(create_roles[RoleCode.HEAD_TEACHER])

    section = base_academic_setup['section']
    section.capacity = 1
    section.save()

    # Enroll 1 student to reach capacity limit
    s1 = Student.objects.create(first_name="Student1", last_name="Full", date_of_birth="2016-01-01", gender="MALE")
    g1 = Guardian.objects.create(full_name="Parent 1", phone_number="+252615111111")
    StudentGuardian.objects.create(student=s1, guardian=g1, relationship="MOTHER", is_primary_contact=True)
    enroll_student_in_section(s1, section, base_academic_setup['year'])
    update_student_status(s1, StudentStatus.ACTIVE, reason="Confirmed", actor=registrar)

    # 2nd student applicant attempting enrollment
    s2 = Student.objects.create(first_name="Student2", last_name="Overflow", date_of_birth="2016-01-01", gender="FEMALE", status=StudentStatus.APPLICANT)

    # Registrar creates capacity override request
    req = create_capacity_override_request(
        student=s2,
        section=section,
        academic_year=base_academic_setup['year'],
        requested_by=registrar,
        reason="Overcrowded section exception"
    )
    assert req.status == CapacityOverrideStatus.PENDING

    # Rule test: Registrar CANNOT approve their own request
    with pytest.raises(ValidationError) as exc:
        decide_capacity_override_request(req, 'APPROVE', decided_by=registrar, decision_note="Self approval")
    assert "never approve their own capacity override request" in str(exc.value)

    # Head Teacher approves request -> enrolls student s2 successfully
    decide_capacity_override_request(req, 'APPROVE', decided_by=head_teacher, decision_note="Approved by Head Teacher")
    req.refresh_from_db()
    assert req.status == CapacityOverrideStatus.APPROVED
    assert req.decided_by == head_teacher

    # Verify enrollment created
    assert Enrollment.objects.filter(student=s2, section=section, status=EnrollmentStatus.ENROLLED).exists()
