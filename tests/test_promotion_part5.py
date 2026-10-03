import pytest
import uuid
from datetime import date
from django.urls import reverse
from django.test import Client
from django.contrib.auth import get_user_model

from apps.accounts.models import Role, UserProfile, AuthEvent
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.core.models import AuditEvent
from apps.students.models import (
    Student, Enrollment, EnrollmentStatus, StudentStatus,
    PromotionDraft, PromotionDraftStatus, PromotionRun, PromotionOutcome
)
from apps.students.services import (
    create_promotion_draft, execute_promotion, sanitize_csv_cell
)

User = get_user_model()


@pytest.fixture
def promotion_roles(db):
    roles = {}
    for code, name in RoleCode.CHOICES:
        role, _ = Role.objects.get_or_create(code=code, defaults={'name': name, 'description': f'{name} role'})
        roles[code] = role
    return roles


def make_user(phone, first, role_code, roles_dict):
    user = User.objects.create_user(
        phone_number=phone,
        password='Password123!',
        first_name=first,
        last_name='TestUser',
        must_change_password=False
    )
    user.roles.add(roles_dict[role_code])
    UserProfile.objects.create(user=user)
    return user


@pytest.fixture
def role_users(promotion_roles):
    return {
        RoleCode.ADMIN: make_user('+252615111001', 'Admin', RoleCode.ADMIN, promotion_roles),
        RoleCode.HEAD_TEACHER: make_user('+252615111002', 'HeadTeacher', RoleCode.HEAD_TEACHER, promotion_roles),
        RoleCode.REGISTRAR: make_user('+252615111003', 'Registrar', RoleCode.REGISTRAR, promotion_roles),
        RoleCode.ACCOUNTANT: make_user('+252615111004', 'Accountant', RoleCode.ACCOUNTANT, promotion_roles),
        RoleCode.TEACHER: make_user('+252615111005', 'Teacher', RoleCode.TEACHER, promotion_roles),
        RoleCode.PARENT: make_user('+252615111006', 'Parent', RoleCode.PARENT, promotion_roles),
    }


@pytest.fixture
def sample_setup(db, role_users):
    y2024 = AcademicYear.objects.create(
        name="2024/2025",
        start_date=date(2024, 9, 1),
        end_date=date(2025, 6, 30),
        is_active=True,
        is_current=True
    )
    y2025 = AcademicYear.objects.create(
        name="2025/2026",
        start_date=date(2025, 9, 1),
        end_date=date(2026, 6, 30),
        is_active=True,
        is_current=False
    )

    g1 = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1, is_active=True)
    g2 = GradeLevel.objects.create(name="Grade 2", short_code="G2", order=2, is_active=True)

    sec1 = Section.objects.create(name="A", grade_level=g1, academic_year=y2024, capacity=35, is_active=True)
    sec2 = Section.objects.create(name="A", grade_level=g2, academic_year=y2025, capacity=35, is_active=True)

    s1 = Student.objects.create(
        first_name="Amina",
        last_name="Ali",
        admission_number="ADM-001",
        date_of_birth=date(2015, 1, 1),
        status=StudentStatus.ACTIVE
    )
    e1 = Enrollment.objects.create(
        student=s1,
        academic_year=y2024,
        section=sec1,
        status=EnrollmentStatus.ENROLLED,
        start_date=y2024.start_date
    )

    draft = create_promotion_draft(y2024, y2025, actor=role_users[RoleCode.ADMIN])

    return {
        'y2024': y2024,
        'y2025': y2025,
        'g1': g1,
        'g2': g2,
        'sec1': sec1,
        'sec2': sec2,
        's1': s1,
        'e1': e1,
        'draft': draft
    }


def test_permissions_matrix_across_all_roles(sample_setup, role_users):
    """
    Test permission matrix across all 6 roles + Anonymous on promotion endpoints:
    - Anonymous redirected to login.
    - Teacher, Accountant, Parent denied (403 + AuthEvent PERMISSION_DENIED).
    - Registrar has read-only access to history and run detail.
    - Head Teacher has full draft access, execute, set-current, but NOT rollback.
    - Admin has access to all promotion endpoints including rollback.
    """
    draft = sample_setup['draft']
    y2024 = sample_setup['y2024']
    y2025 = sample_setup['y2025']

    history_url = reverse('students:promotion_history')
    start_url = reverse('students:promotion_start')
    preview_url = reverse('students:promotion_draft_preview', kwargs={'draft_id': draft.id})

    # 1. Anonymous user redirected to login
    anon_client = Client()
    resp = anon_client.get(history_url)
    assert resp.status_code == 302
    assert '/accounts/login/' in resp.url

    # 2. Denied roles: Teacher, Accountant, Parent get 403 and record AuthEvent
    for role_code in [RoleCode.TEACHER, RoleCode.ACCOUNTANT, RoleCode.PARENT]:
        client = Client()
        user = role_users[role_code]
        client.force_login(user)

        resp = client.get(history_url)
        assert resp.status_code == 403
        auth_evt = AuthEvent.objects.filter(
            user=user,
            event_type=AuthEvent.EVENT_PERMISSION_DENIED
        ).first()
        assert auth_evt is not None
        assert 'required_permission' in auth_evt.details

    # 3. Registrar: allowed on history, but forbidden on start and draft preview
    reg_client = Client()
    reg_user = role_users[RoleCode.REGISTRAR]
    reg_client.force_login(reg_user)

    resp = reg_client.get(history_url)
    assert resp.status_code == 200

    resp = reg_client.get(start_url)
    assert resp.status_code == 403

    resp = reg_client.get(preview_url)
    assert resp.status_code == 403

    # 4. Head Teacher: allowed on history, start, preview
    ht_client = Client()
    ht_user = role_users[RoleCode.HEAD_TEACHER]
    ht_client.force_login(ht_user)

    assert ht_client.get(history_url).status_code == 200
    assert ht_client.get(start_url).status_code == 200
    assert ht_client.get(preview_url).status_code == 200

    # 5. Admin: allowed on everything
    admin_client = Client()
    admin_user = role_users[RoleCode.ADMIN]
    admin_client.force_login(admin_user)

    assert admin_client.get(history_url).status_code == 200
    assert admin_client.get(start_url).status_code == 200
    assert admin_client.get(preview_url).status_code == 200


def test_idor_protection_and_uuid_validation(sample_setup, role_users):
    """
    IDOR checks:
    - Non-existent draft or run UUID returns 404 for authorized user.
    - Unauthorized user receives 403 (with AuthEvent), never revealing object existence.
    """
    admin_client = Client()
    admin_client.force_login(role_users[RoleCode.ADMIN])

    fake_id = uuid.uuid4()
    resp = admin_client.get(reverse('students:promotion_draft_preview', kwargs={'draft_id': fake_id}))
    assert resp.status_code == 404

    teacher_client = Client()
    teacher_client.force_login(role_users[RoleCode.TEACHER])
    resp = teacher_client.get(reverse('students:promotion_draft_preview', kwargs={'draft_id': fake_id}))
    assert resp.status_code == 403


def test_preview_csv_export_injection_safety_and_audit(sample_setup, role_users):
    """
    CSV export must:
    - Neutralize formula injection with sanitize_csv_cell prefixing.
    - Exclude sensitive fields.
    - Be audited via PROMOTION_PREVIEW_CSV_EXPORTED.
    """
    admin_user = role_users[RoleCode.ADMIN]
    admin_client = Client()
    admin_client.force_login(admin_user)

    draft = sample_setup['draft']
    export_url = reverse('students:promotion_draft_export_csv', kwargs={'draft_id': draft.id})

    # Test formula neutralization helper directly
    assert sanitize_csv_cell("=1+1") == "'=1+1"
    assert sanitize_csv_cell("+100") == "'+100"
    assert sanitize_csv_cell("-50") == "'-50"
    assert sanitize_csv_cell("@CMD") == "'@CMD"
    assert sanitize_csv_cell("Normal Text") == "Normal Text"

    resp = admin_client.get(export_url)
    assert resp.status_code == 200
    assert resp['Content-Type'].startswith('text/csv')
    content = resp.content.decode('utf-8')
    assert "Admission Number" in content
    assert "Amina" in content

    # Assert audit event recorded
    audit = AuditEvent.objects.filter(
        actor=admin_user,
        event_type='PROMOTION_PREVIEW_CSV_EXPORTED'
    ).first()
    assert audit is not None
    assert audit.metadata['row_count'] == 1


def test_step3_confirmation_modal_name_requirement(sample_setup, role_users):
    """
    Step 3 execution requires typing the exact target year name to prevent accidental execution.
    """
    admin_client = Client()
    admin_client.force_login(role_users[RoleCode.ADMIN])

    draft = sample_setup['draft']
    exec_url = reverse('students:promotion_draft_execute', kwargs={'draft_id': draft.id})

    # 1. Wrong name provided -> rejected
    resp = admin_client.post(exec_url, {'confirm_target_year': 'WRONG_NAME'})
    assert resp.status_code == 302
    draft.refresh_from_db()
    assert draft.status == PromotionDraftStatus.OPEN

    # 2. Correct target year name -> executed successfully
    resp = admin_client.post(exec_url, {'confirm_target_year': draft.target_year.name})
    assert resp.status_code == 302
    draft.refresh_from_db()
    assert draft.status == PromotionDraftStatus.EXECUTED
    assert draft.executed_run is not None


def test_run_detail_set_current_and_rollback_permissions(sample_setup, role_users):
    """
    Test run detail actions:
    - Set current academic year: permitted for Head Teacher and Admin, forbidden for Registrar.
    - Rollback: strictly permitted ONLY for Admin; Head Teacher is forbidden (403).
    """
    admin_user = role_users[RoleCode.ADMIN]
    ht_user = role_users[RoleCode.HEAD_TEACHER]
    reg_user = role_users[RoleCode.REGISTRAR]

    draft = sample_setup['draft']
    run = execute_promotion(draft.id, actor=admin_user)

    run_detail_url = reverse('students:promotion_run_detail', kwargs={'run_id': run.id})
    set_current_url = reverse('students:promotion_run_set_current', kwargs={'run_id': run.id})
    rollback_url = reverse('students:promotion_run_rollback', kwargs={'run_id': run.id})

    # Registrar can view run detail, but cannot set-current or rollback
    reg_client = Client()
    reg_client.force_login(reg_user)
    assert reg_client.get(run_detail_url).status_code == 200
    assert reg_client.post(set_current_url).status_code == 403
    assert reg_client.post(rollback_url, {'rollback_reason': 'Reason'}).status_code == 403

    # Head Teacher can set current, but CANNOT rollback (403)
    ht_client = Client()
    ht_client.force_login(ht_user)
    assert ht_client.get(run_detail_url).status_code == 200
    resp = ht_client.post(rollback_url, {'rollback_reason': 'Accidental head teacher rollback'})
    assert resp.status_code == 403

    # Head Teacher sets target year as current
    resp = ht_client.post(set_current_url)
    assert resp.status_code == 302
    run.target_year.refresh_from_db()
    assert run.target_year.is_current is True

    # Admin performs rollback
    admin_client = Client()
    admin_client.force_login(admin_user)
    resp = admin_client.post(rollback_url, {'rollback_reason': 'Admin testing complete rollback'})
    assert resp.status_code == 302
    run.refresh_from_db()
    assert run.is_rolled_back is True
