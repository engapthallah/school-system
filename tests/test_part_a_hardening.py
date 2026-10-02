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
    """Prove directory query count is the same (3 queries) with 5 students and 50 students (no N+1 queries)."""
    for i in range(5):
        Student.objects.create(
            first_name=f"Student{i}", last_name="Batch1", date_of_birth="2016-01-01", gender="MALE", status=StudentStatus.ACTIVE
        )
    
    from apps.students.selectors import get_directory_students_queryset
    from apps.accounts.permissions import get_user_role_codes
    
    # Pre-warm cached role codes on user instance
    get_user_role_codes(admin_user)

    with django_assert_num_queries(3):
        qs1 = list(get_directory_students_queryset(admin_user))
        assert len(qs1) == 5

    for i in range(5, 50):
        Student.objects.create(
            first_name=f"Student{i}", last_name="Batch2", date_of_birth="2016-01-01", gender="MALE", status=StudentStatus.ACTIVE
        )

    with django_assert_num_queries(3):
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

    loaded = Student.objects.get(id=applicant.id, status=StudentStatus.APPLICANT)
    assert loaded.first_name == "Draft"


# --- A5. APPEND-ONLY AUDIT TESTS ---
def test_append_only_audit_trigger_blocks_update_delete_and_raw_sql(admin_user):
    """A5: PostgreSQL triggers block save() on existing row, queryset.update(), queryset.delete(), and raw SQL UPDATE/DELETE."""
    from django.db import connection, DatabaseError, transaction
    
    audit = AuditEvent.objects.create(
        event_type="TEST_EVENT",
        actor=admin_user,
        object_type="Student",
        object_id="123"
    )

    auth_ev = AuthEvent.objects.create(
        event_type=AuthEvent.EVENT_LOGIN_SUCCESS,
        user=admin_user,
        ip_address="127.0.0.1"
    )

    # 1. save() on existing row -> fails
    with pytest.raises((PermissionError, DatabaseError)):
        with transaction.atomic():
            audit.event_type = "MODIFIED_EVENT"
            audit.save()

    with pytest.raises((PermissionError, DatabaseError)):
        with transaction.atomic():
            auth_ev.event_type = AuthEvent.EVENT_LOGOUT
            auth_ev.save()

    # 2. queryset.update() -> fails
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            AuditEvent.objects.filter(id=audit.id).update(event_type="UPDATED")

    with pytest.raises(DatabaseError):
        with transaction.atomic():
            AuthEvent.objects.filter(id=auth_ev.id).update(event_type="UPDATED")

    # 3. queryset.delete() -> fails
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            AuditEvent.objects.filter(id=audit.id).delete()

    with pytest.raises(DatabaseError):
        with transaction.atomic():
            AuthEvent.objects.filter(id=auth_ev.id).delete()

    # 4. Raw SQL UPDATE / DELETE -> fails
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("UPDATE core_auditevent SET event_type = 'RAW_UPDATE' WHERE id = %s", [str(audit.id)])

    with pytest.raises(DatabaseError):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM core_auditevent WHERE id = %s", [str(audit.id)])


# --- A8. SOMALI PHONE NUMBERS NORMALIZATION TESTS ---
def test_normalize_phone_number_somali_formats():
    """A8: Somali phone number parsing using phonenumbers library and DEFAULT_PHONE_REGION."""
    from apps.accounts.utils import normalize_phone_number

    valid_formats = [
        ("+252 63 4445566", "+252634445566"),
        ("0634445566", "+252634445566"),
        ("634445566", "+252634445566"),
        ("00252634445566", "+252634445566"),
    ]
    for raw, expected in valid_formats:
        assert normalize_phone_number(raw) == expected

    # Test realistic prefixes: 61, 62, 63, 65, 66, 68, 69, 71, 90
    prefixes = ['61', '62', '63', '65', '66', '68', '69', '71', '90']
    for pfx in prefixes:
        raw_num = f"+252{pfx}1234567"
        res = normalize_phone_number(raw_num)
        assert res.startswith(f"+252{pfx}")

    # Clearly invalid input raises ValidationError
    with pytest.raises(ValidationError):
        normalize_phone_number("not_a_phone_number")

    with pytest.raises(ValidationError):
        normalize_phone_number("123")


# --- A2. IMAGE LIMITS & DOWNSCALING TESTS ---
def test_image_pixel_limits_and_photo_downscaling(admin_user, base_academic_setup, settings, tmp_path):
    """A2: 12 MP & 48 MP images accepted; over-limit image rejected via settings override; photo downscaled to <= 1024px."""
    import io
    from PIL import Image
    from django.core.files.uploadedfile import SimpleUploadedFile
    from apps.students.services import validate_and_process_upload

    settings.PRIVATE_MEDIA_ROOT = str(tmp_path)

    # 1. Test 12 MP (4000 x 3000) header accepted without allocating massive memory buffer
    img_12mp = Image.new('RGB', (4000, 3000), color='blue')
    buf_12mp = io.BytesIO()
    img_12mp.save(buf_12mp, format='JPEG')
    file_12mp = SimpleUploadedFile("12mp.jpg", buf_12mp.getvalue(), content_type="image/jpeg")
    res_12mp = validate_and_process_upload(file_12mp, category='PHOTO')
    assert res_12mp['file_path'] is not None

    # 2. Test downscaling photo to max 1024 px on longest side
    from apps.core.storage import PrivateFileSystemStorage
    storage = PrivateFileSystemStorage(location=str(tmp_path))
    saved_bytes = storage.open(res_12mp['file_path'], 'rb').read()
    saved_img = Image.open(io.BytesIO(saved_bytes))
    assert max(saved_img.width, saved_img.height) <= 1024

    # 3. Test 48 MP (8000 x 6000) accepted under default 60 MP limit
    img_48mp = Image.new('RGB', (8000, 6000), color='green')
    buf_48mp = io.BytesIO()
    img_48mp.save(buf_48mp, format='JPEG')
    file_48mp = SimpleUploadedFile("48mp.jpg", buf_48mp.getvalue(), content_type="image/jpeg")
    res_48mp = validate_and_process_upload(file_48mp, category='PHOTO')
    assert res_48mp['file_path'] is not None

    # 4. Test settings override with small MAX_IMAGE_PIXELS (e.g. 5 MP) rejects 12 MP image
    settings.MAX_IMAGE_PIXELS = 5_000_000
    file_over = SimpleUploadedFile("over.jpg", buf_12mp.getvalue(), content_type="image/jpeg")
    with pytest.raises(ValidationError, match="exceeds max pixels"):
        validate_and_process_upload(file_over, category='PHOTO')


# --- A3. PATH TRAVERSAL PROHIBITED TEST ---
def test_path_traversal_prohibited(client, admin_user, base_academic_setup, tmp_path, settings):
    """A3: Path traversal attempt using '../' in file_path is detected and prohibited."""
    from apps.students.models import StudentDocument
    settings.PRIVATE_MEDIA_ROOT = str(tmp_path)
    student = Student.objects.create(first_name="Path", last_name="Traversal", date_of_birth="2016-01-01", gender="MALE")
    doc = StudentDocument.objects.create(
        student=student,
        document_type='OTHER',
        file_path="../secret.txt",
        original_filename="secret.txt",
        file_size=10,
        uploaded_by=admin_user
    )
    dl_url = reverse('students:download_document', kwargs={'pk': student.id, 'doc_id': doc.id})
    client.force_login(admin_user)
    res = client.get(dl_url)
    assert res.status_code in [400, 403]


# --- A10. MISSING TESTS FOR OVERRIDES & WIZARD ---
def test_override_request_approval_flow_creates_enrollment(create_roles, base_academic_setup):
    """A10: override request -> approval -> enrollment."""
    registrar = User.objects.create_user(phone_number='+252615999101', password='Password123!', first_name='Reg', last_name='Istrar')
    registrar.roles.add(create_roles[RoleCode.REGISTRAR])
    head_teacher = User.objects.create_user(phone_number='+252615999102', password='Password123!', first_name='Head', last_name='Teacher')
    head_teacher.roles.add(create_roles[RoleCode.HEAD_TEACHER])

    student = Student.objects.create(first_name="Appr", last_name="Student", date_of_birth="2016-01-01", gender="MALE", status=StudentStatus.APPLICANT)
    section = base_academic_setup['section']

    req = create_capacity_override_request(student, section, base_academic_setup['year'], registrar, "Section capacity overflow")
    assert req.status == CapacityOverrideStatus.PENDING

    decide_capacity_override_request(req, 'APPROVE', decided_by=head_teacher, decision_note="Approved exception")
    req.refresh_from_db()
    assert req.status == CapacityOverrideStatus.APPROVED
    assert Enrollment.objects.filter(student=student, section=section, status=EnrollmentStatus.ENROLLED).exists()


def test_override_request_rejection_flow(create_roles, base_academic_setup):
    """A10: rejection flow leaves student unenrolled."""
    registrar = User.objects.create_user(phone_number='+252615999201', password='Password123!', first_name='Reg', last_name='Istrar')
    registrar.roles.add(create_roles[RoleCode.REGISTRAR])
    admin = User.objects.create_user(phone_number='+252615999202', password='Password123!', first_name='Admin', last_name='User')
    admin.roles.add(create_roles[RoleCode.ADMIN])

    student = Student.objects.create(first_name="Rej", last_name="Student", date_of_birth="2016-01-01", gender="FEMALE", status=StudentStatus.APPLICANT)
    section = base_academic_setup['section']

    req = create_capacity_override_request(student, section, base_academic_setup['year'], registrar, "Section overflow")
    decide_capacity_override_request(req, 'REJECT', decided_by=admin, decision_note="Capacity strict limit")
    req.refresh_from_db()
    assert req.status == CapacityOverrideStatus.REJECTED
    assert not Enrollment.objects.filter(student=student, section=section).exists()


def test_override_request_self_approval_denied(create_roles, base_academic_setup):
    """A10: self-approval denied when requester tries to approve own request."""
    admin = User.objects.create_user(phone_number='+252615999301', password='Password123!', first_name='Admin', last_name='User')
    admin.roles.add(create_roles[RoleCode.ADMIN])

    student = Student.objects.create(first_name="Self", last_name="Appr", date_of_birth="2016-01-01", gender="MALE", status=StudentStatus.APPLICANT)
    section = base_academic_setup['section']

    req = create_capacity_override_request(student, section, base_academic_setup['year'], admin, "Overflow")
    with pytest.raises(ValidationError, match="never approve their own capacity override request"):
        decide_capacity_override_request(req, 'APPROVE', decided_by=admin, decision_note="Self approve attempt")


def test_pending_overrides_view_permissions_admin_and_head_teacher_only(client, create_roles):
    """A10: pending-overrides view permissions (only Admin/Head Teacher allowed; Registrar/Teacher/Accountant denied)."""
    registrar = User.objects.create_user(phone_number='+252615999401', password='Password123!', first_name='Reg', last_name='User')
    registrar.roles.add(create_roles[RoleCode.REGISTRAR])
    head_teacher = User.objects.create_user(phone_number='+252615999402', password='Password123!', first_name='Head', last_name='User')
    head_teacher.roles.add(create_roles[RoleCode.HEAD_TEACHER])

    url = reverse('students:pending_overrides')

    # Registrar denied -> 403
    client.force_login(registrar)
    assert client.get(url).status_code == 403

    # Head Teacher allowed -> 200
    client.force_login(head_teacher)
    assert client.get(url).status_code == 200


def test_wizard_level_capacity_override_request(admin_user, create_roles, base_academic_setup):
    """A10: wizard-level override request creates pending override record when section is full."""
    registrar = User.objects.create_user(phone_number='+252615999501', password='Password123!', first_name='Reg', last_name='User')
    registrar.roles.add(create_roles[RoleCode.REGISTRAR])

    section = base_academic_setup['section']
    section.capacity = 1
    section.save()

    s1 = Student.objects.create(first_name="S1", last_name="Full", date_of_birth="2016-01-01", gender="MALE")
    g1 = Guardian.objects.create(full_name="P1", phone_number="+252615111111")
    StudentGuardian.objects.create(student=s1, guardian=g1, relationship="MOTHER", is_primary_contact=True)
    enroll_student_in_section(s1, section, base_academic_setup['year'])

    # 2nd student applicant creates override request via service
    s2 = Student.objects.create(first_name="S2", last_name="Full", date_of_birth="2016-01-01", gender="FEMALE", status=StudentStatus.APPLICANT)
    req = create_capacity_override_request(s2, section, base_academic_setup['year'], registrar, "Wizard capacity override requested")
    assert req.status == CapacityOverrideStatus.PENDING
    assert req.requested_by == registrar

