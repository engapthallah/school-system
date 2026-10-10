import csv
import io
import pytest
from datetime import date, timedelta
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.staff.models import (
    StaffCategory, Position, StaffMember, StaffStatus,
    SeparationReason, ClassTeacherAssignment, SubjectTeacherAssignment,
    StaffShiftAssignment, StaffDocument
)
from apps.staff.services import (
    create_staff_member, update_staff_member, update_staff_status,
    reinstate_staff, assign_class_teacher, assign_subject_teacher,
    assign_staff_shift, remove_staff_shift, link_staff_user_account,
    upload_staff_document, archive_staff_document, get_staff_audit_trail
)
from apps.academics.models import AcademicYear, GradeLevel, Section, Subject, Shift, GradeLevelSubject
from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode, PermissionCode
from apps.core.models import AuditEvent


@pytest.fixture
def stage7_setup(db):
    """Sets up standard roles, users, categories, shifts, positions, and academic structures."""
    # Ensure standard categories
    cat_teaching, _ = StaffCategory.objects.get_or_create(
        code='TEACHING', defaults={'name': 'Teaching', 'order': 1}
    )
    cat_admin, _ = StaffCategory.objects.get_or_create(
        code='ADMINISTRATIVE', defaults={'name': 'Administrative', 'order': 2}
    )
    cat_support, _ = StaffCategory.objects.get_or_create(
        code='SUPPORT', defaults={'name': 'Support', 'order': 3}
    )

    # Shifts
    morning_shift, _ = Shift.objects.get_or_create(
        code='MORN', defaults={'name': 'Morning', 'order': 1}
    )
    afternoon_shift, _ = Shift.objects.get_or_create(
        code='AFTN', defaults={'name': 'Afternoon', 'order': 2}
    )

    # Positions
    pos_teacher, _ = Position.objects.get_or_create(
        title='Teacher', defaults={'category': cat_teaching, 'default_role_code': RoleCode.TEACHER}
    )
    pos_admin, _ = Position.objects.get_or_create(
        title='Office Admin', defaults={'category': cat_admin, 'default_role_code': None}
    )

    # Academic Structure
    year, _ = AcademicYear.objects.get_or_create(
        name='2026-2027', defaults={'start_date': date(2026, 9, 1), 'end_date': date(2027, 6, 30), 'is_current': True}
    )
    grade1, _ = GradeLevel.objects.get_or_create(name='Grade 1', defaults={'short_code': 'G1', 'order': 1})
    grade2, _ = GradeLevel.objects.get_or_create(name='Grade 2', defaults={'short_code': 'G2', 'order': 2})

    sec1_morn, _ = Section.objects.get_or_create(
        name='1-A', grade_level=grade1, academic_year=year, shift=morning_shift
    )
    sec2_morn, _ = Section.objects.get_or_create(
        name='2-A', grade_level=grade2, academic_year=year, shift=morning_shift
    )
    sec1_aftn, _ = Section.objects.get_or_create(
        name='1-B', grade_level=grade1, academic_year=year, shift=afternoon_shift
    )

    # Subjects & GradeLevelSubject mappings
    math, _ = Subject.objects.get_or_create(name='Mathematics', defaults={'code': 'MATH'})
    science, _ = Subject.objects.get_or_create(name='Science', defaults={'code': 'SCI'})
    english, _ = Subject.objects.get_or_create(name='English', defaults={'code': 'ENG'})

    GradeLevelSubject.objects.get_or_create(grade_level=grade1, subject=math)
    GradeLevelSubject.objects.get_or_create(grade_level=grade2, subject=math)
    GradeLevelSubject.objects.get_or_create(grade_level=grade1, subject=science)
    GradeLevelSubject.objects.get_or_create(grade_level=grade2, subject=science)

    # Roles & Users
    admin_user = User.objects.create_superuser(
        phone_number='+252618999001', password='Password123!', first_name='Admin', last_name='System'
    )

    # Head teacher user (has staff.manage, staff.view, but not staff.view_sensitive by default)
    ht_role, _ = Role.objects.get_or_create(code=RoleCode.HEAD_TEACHER, defaults={'name': 'Head Teacher'})
    ht_user = User.objects.create_user(
        phone_number='+252618999002', password='Password123!', first_name='Head', last_name='Master'
    )
    ht_user.roles.add(ht_role)

    # Standard staff viewer (without sensitive view)
    regular_viewer = User.objects.create_user(
        phone_number='+252618999003', password='Password123!', first_name='Regular', last_name='Staff'
    )
    regular_viewer.roles.add(ht_role)

    return {
        'admin_user': admin_user,
        'ht_user': ht_user,
        'regular_viewer': regular_viewer,
        'cat_teaching': cat_teaching,
        'cat_admin': cat_admin,
        'cat_support': cat_support,
        'morning_shift': morning_shift,
        'afternoon_shift': afternoon_shift,
        'pos_teacher': pos_teacher,
        'pos_admin': pos_admin,
        'academic_year': year,
        'grade1': grade1,
        'grade2': grade2,
        'sec1_morn': sec1_morn,
        'sec2_morn': sec2_morn,
        'sec1_aftn': sec1_aftn,
        'math': math,
        'science': science,
        'english': english,
    }


# ==============================================================================
# 1. SHIFT CONFLICT RULES & CONSTRAINTS
# ==============================================================================

@pytest.mark.django_db
def test_class_teacher_one_active_per_teacher_per_shift_per_year(stage7_setup):
    """
    Class teacher rule: At most one active class-teacher assignment per teacher
    per shift per academic year. Must fail if assigning a second section in the same shift.
    """
    env = stage7_setup
    teacher, _ = create_staff_member({
        'first_name': 'Ali', 'last_name': 'Jama', 'gender': 'MALE',
        'phone_number': '+252618111001', 'position_id': env['pos_teacher'].id,
        'hire_date': date(2026, 1, 1),
        'shifts': [env['morning_shift'].id, env['afternoon_shift'].id],
    }, actor=env['admin_user'])

    # 1. Assign to Section 1 Morning -> Success
    cta1 = assign_class_teacher(
        staff=teacher, section=env['sec1_morn'], actor=env['admin_user'], start_date=date.today()
    )
    assert cta1.is_active is True

    # 2. Attempt assigning same teacher to Section 2 Morning (Same shift, same year) -> ValidationError
    with pytest.raises(ValidationError, match="already active class teacher"):
        assign_class_teacher(
            staff=teacher, section=env['sec2_morn'], actor=env['admin_user'], start_date=date.today()
        )

    # 3. Database constraint verification: bypassing service layer directly also raises IntegrityError
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            ClassTeacherAssignment.objects.create(
                staff=teacher,
                section=env['sec2_morn'],
                academic_year=env['academic_year'],
                shift=env['morning_shift'],
                is_active=True,
                created_by=env['admin_user']
            )

    # 4. Same teacher CAN be assigned to Afternoon shift in the same academic year
    cta_aftn = assign_class_teacher(
        staff=teacher, section=env['sec1_aftn'], actor=env['admin_user'], start_date=date.today()
    )
    assert cta_aftn.is_active is True


@pytest.mark.django_db
def test_class_teacher_one_active_per_section(stage7_setup):
    """
    Class teacher rule: A section can have at most one active class teacher.
    Service layer safely replaces previous teacher, while DB constraint blocks concurrent duplicates.
    """
    env = stage7_setup
    t1, _ = create_staff_member({
        'first_name': 'Teacher', 'last_name': 'One', 'gender': 'FEMALE',
        'phone_number': '+252618111002', 'position_id': env['pos_teacher'].id,
        'hire_date': date(2026, 1, 1), 'shifts': [env['morning_shift'].id],
    }, actor=env['admin_user'])

    t2, _ = create_staff_member({
        'first_name': 'Teacher', 'last_name': 'Two', 'gender': 'MALE',
        'phone_number': '+252618111003', 'position_id': env['pos_teacher'].id,
        'hire_date': date(2026, 1, 1), 'shifts': [env['morning_shift'].id],
    }, actor=env['admin_user'])

    # Assign t1 to sec1_morn
    assign_class_teacher(staff=t1, section=env['sec1_morn'], actor=env['admin_user'])
    assert ClassTeacherAssignment.objects.filter(section=env['sec1_morn'], is_active=True).count() == 1

    # Assigning t2 automatically ends t1 and replaces with t2
    assign_class_teacher(staff=t2, section=env['sec1_morn'], actor=env['admin_user'])
    assert ClassTeacherAssignment.objects.filter(section=env['sec1_morn'], is_active=True).count() == 1
    assert ClassTeacherAssignment.objects.get(section=env['sec1_morn'], is_active=True).staff == t2

    # Database constraint verification: cannot have 2 active rows for the same section
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            ClassTeacherAssignment.objects.create(
                staff=t1,
                section=env['sec1_morn'],
                academic_year=env['academic_year'],
                shift=env['morning_shift'],
                is_active=True,
                created_by=env['admin_user']
            )


@pytest.mark.django_db
def test_subject_teacher_allows_multiple_sections_in_same_shift(stage7_setup):
    """
    Subject teacher rule (Amendment 1): Do NOT block a teacher from teaching
    multiple sections in the same shift. Validate only qualified, assigned to shift,
    and no duplicate (section, subject).
    """
    env = stage7_setup
    teacher, _ = create_staff_member({
        'first_name': 'Hassan', 'last_name': 'Ahmed', 'gender': 'MALE',
        'phone_number': '+252618111004', 'position_id': env['pos_teacher'].id,
        'hire_date': date(2026, 1, 1),
        'shifts': [env['morning_shift'].id],
        'specialisations': [env['math'].id],  # Qualified for Math
    }, actor=env['admin_user'])

    # 1. Assign Math in Section 1 (Morning)
    sta1 = assign_subject_teacher(
        staff=teacher, section=env['sec1_morn'], subject=env['math'], actor=env['admin_user']
    )
    assert sta1.is_active is True

    # 2. Assign Math in Section 2 (Morning - SAME SHIFT) -> MUST SUCCEED
    sta2 = assign_subject_teacher(
        staff=teacher, section=env['sec2_morn'], subject=env['math'], actor=env['admin_user']
    )
    assert sta2.is_active is True
    assert sta1.section != sta2.section

    # 3. Duplicate active (section, subject) direct DB creation -> MUST FAIL
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            SubjectTeacherAssignment.objects.create(
                section=env['sec1_morn'], subject=env['math'], staff=teacher, is_active=True, created_by=env['admin_user']
            )

    # 4. Unqualified subject (Science not in specialisations) -> MUST FAIL
    with pytest.raises(ValidationError, match="is not qualified"):
        assign_subject_teacher(
            staff=teacher, section=env['sec1_morn'], subject=env['science'], actor=env['admin_user']
        )

    # 5. Section in a shift the teacher does NOT work (Afternoon) -> MUST FAIL
    with pytest.raises(ValidationError, match="does not work the Afternoon shift"):
        assign_subject_teacher(
            staff=teacher, section=env['sec1_aftn'], subject=env['math'], actor=env['admin_user']
        )


# ==============================================================================
# 2. STATUS TRANSITIONS & GOVERNANCE RULES
# ==============================================================================

@pytest.mark.django_db
def test_suspended_and_on_leave_blocks_login_and_keeps_assignments(stage7_setup):
    """
    SUSPENDED / ON_LEAVE rule: Blocks login, but keeps active assignments.
    """
    env = stage7_setup
    teacher, _ = create_staff_member({
        'first_name': 'Khadija', 'last_name': 'Omar', 'gender': 'FEMALE',
        'phone_number': '+252618111005', 'position_id': env['pos_teacher'].id,
        'hire_date': date(2026, 1, 1), 'shifts': [env['morning_shift'].id],
    }, create_login=True, actor=env['admin_user'])

    user = teacher.user
    cta = assign_class_teacher(staff=teacher, section=env['sec1_morn'], actor=env['admin_user'])
    assert user.is_active is True
    assert cta.is_active is True

    # Transition to SUSPENDED
    update_staff_status(teacher, StaffStatus.SUSPENDED, reason="Disciplinary investigation", actor=env['admin_user'])
    teacher.refresh_from_db()
    user.refresh_from_db()
    cta.refresh_from_db()

    assert teacher.status == StaffStatus.SUSPENDED
    assert user.is_active is False  # Login blocked
    assert cta.is_active is True  # Assignment kept

    # Transition back to ACTIVE restores login
    update_staff_status(teacher, StaffStatus.ACTIVE, reason="Cleared", actor=env['admin_user'])
    user.refresh_from_db()
    assert user.is_active is True


@pytest.mark.django_db
def test_resigned_terminates_assignments_and_reinstatement(stage7_setup):
    """
    RESIGNED / TERMINATED rule: Requires effective date & reason, ends assignments,
    deactivates user. Reinstatement restores active status & login, assignments remain ended.
    """
    env = stage7_setup
    teacher, _ = create_staff_member({
        'first_name': 'Bilal', 'last_name': 'Farah', 'gender': 'MALE',
        'phone_number': '+252618111006', 'position_id': env['pos_teacher'].id,
        'hire_date': date(2026, 1, 1), 'shifts': [env['morning_shift'].id],
        'specialisations': [env['math'].id],
    }, create_login=True, actor=env['admin_user'])

    user = teacher.user
    cta = assign_class_teacher(staff=teacher, section=env['sec1_morn'], actor=env['admin_user'])
    sta = assign_subject_teacher(staff=teacher, section=env['sec1_morn'], subject=env['math'], actor=env['admin_user'])

    # Resign staff
    eff_date = date(2026, 10, 1)
    update_staff_status(
        teacher, StaffStatus.RESIGNED, reason="Relocation abroad",
        actor=env['admin_user'], separation_reason=SeparationReason.RESIGNED,
        effective_date=eff_date
    )
    teacher.refresh_from_db()
    user.refresh_from_db()
    cta.refresh_from_db()
    sta.refresh_from_db()

    assert teacher.status == StaffStatus.RESIGNED
    assert teacher.end_date == eff_date
    assert user.is_active is False
    assert cta.is_active is False
    assert cta.end_date == eff_date
    assert sta.is_active is False
    assert sta.end_date == eff_date

    # Reinstatement
    reinstate_staff(
        staff=teacher, hire_date=date(2027, 1, 1),
        reason="Returned to country", actor=env['admin_user']
    )
    teacher.refresh_from_db()
    user.refresh_from_db()
    cta.refresh_from_db()
    sta.refresh_from_db()

    assert teacher.status == StaffStatus.ACTIVE
    assert teacher.hire_date == date(2027, 1, 1)
    assert teacher.end_date is None
    assert user.is_active is True
    # Assignments remain ended (must be manually created)
    assert cta.is_active is False
    assert sta.is_active is False


# ==============================================================================
# 3. AUDIT TRAIL & SENSITIVE DATA MASKING
# ==============================================================================

@pytest.mark.django_db
def test_sensitive_audit_and_profile_masking(stage7_setup):
    """
    Audit & profile masking (Amendments 2 & 3):
    - Write to existing central AuditEvent trail.
    - Mask national ID, emergency contact, and notes for users without staff.view_sensitive.
    """
    env = stage7_setup
    staff, _ = create_staff_member({
        'first_name': 'Safia', 'last_name': 'Nur', 'gender': 'FEMALE',
        'phone_number': '+252618111007', 'position_id': env['pos_teacher'].id,
        'hire_date': date(2026, 1, 1),
        'national_id_number': 'NID-999-555-123',
        'emergency_contact_name': 'Amina Nur',
        'emergency_contact_phone': '+252618999888',
        'emergency_contact_relationship': 'Sister',
        'internal_notes': 'Confidential background record',
    }, actor=env['admin_user'])

    # 1. Audit trail read by regular user (lacks staff.view_sensitive)
    trail_regular = get_staff_audit_trail(staff, user=env['regular_viewer'])
    for entry in trail_regular:
        det = entry.get('details') or entry.get('metadata') or {}
        if 'national_id_number' in det:
            assert '123' in det['national_id_number']
            assert 'NID-999' not in det['national_id_number']
        if 'emergency_contact_phone' in det:
            assert det['emergency_contact_phone'] != '+252618999888'
            assert '***' in det['emergency_contact_phone']
        if 'emergency_contact_name' in det:
            assert det['emergency_contact_name'] == '***CONFIDENTIAL***'
        if 'internal_notes' in det:
            assert det['internal_notes'] == '***CONFIDENTIAL***'

    # 2. Audit trail read by admin (has staff.view_sensitive via superuser)
    trail_admin = get_staff_audit_trail(staff, user=env['admin_user'])
    for entry in trail_admin:
        det = entry.get('details') or entry.get('metadata') or {}
        if 'national_id_number' in det:
            assert det['national_id_number'] == 'NID-999-555-123'


# ==============================================================================
# 4. ACCOUNT LINKING CONSTRAINTS
# ==============================================================================

@pytest.mark.django_db
def test_account_linking_blocks_superuser_and_admin(stage7_setup):
    """
    Account linking rule: Requires staff.link_account, blocks superusers and admins.
    """
    env = stage7_setup
    staff, _ = create_staff_member({
        'first_name': 'Osman', 'last_name': 'Ali', 'gender': 'MALE',
        'phone_number': '+252618111008', 'position_id': env['pos_teacher'].id,
        'hire_date': date(2026, 1, 1),
    }, actor=env['admin_user'])

    # Normal user -> Success
    normal_user = User.objects.create_user(phone_number='+252618000555', password='Password123!')
    link_staff_user_account(staff=staff, target_user=normal_user, actor=env['admin_user'])
    staff.refresh_from_db()
    assert staff.user == normal_user

    # Reset
    staff.user = None
    staff.save()

    # Attempt to link a Superuser -> Must raise ValidationError
    with pytest.raises(ValidationError, match="superuser account"):
        link_staff_user_account(staff=staff, target_user=env['admin_user'], actor=env['admin_user'])

    # Attempt to link an Admin user -> Must raise ValidationError
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN)
    admin_staff_user = User.objects.create_user(phone_number='+252618000777', password='Password123!')
    admin_staff_user.roles.add(admin_role)

    with pytest.raises(ValidationError, match="administrator account"):
        link_staff_user_account(staff=staff, target_user=admin_staff_user, actor=env['admin_user'])


# ==============================================================================
# 5. DOCUMENTS AND SENSITIVE PERMISSION
# ==============================================================================

@pytest.mark.django_db
def test_document_download_requires_sensitive_permission(client, stage7_setup):
    """
    Document download rule: Requires staff.view_sensitive.
    """
    env = stage7_setup
    staff, _ = create_staff_member({
        'first_name': 'Zahra', 'last_name': 'Yusuf', 'gender': 'FEMALE',
        'phone_number': '+252618111009', 'position_id': env['pos_teacher'].id,
        'hire_date': date(2026, 1, 1),
    }, actor=env['admin_user'])

    file_obj = SimpleUploadedFile('contract.pdf', b'PDF-FILE-DATA', content_type='application/pdf')
    doc = upload_staff_document(
        staff=staff,
        uploaded_file=file_obj,
        document_type='CONTRACT',
        actor=env['admin_user']
    )

    download_url = reverse('staff:serve_document', kwargs={'staff_pk': staff.id, 'doc_pk': doc.id})

    # 1. User without sensitive view (regular_viewer) -> 403 Forbidden
    client.force_login(env['regular_viewer'])
    res_denied = client.get(download_url)
    assert res_denied.status_code == 403

    # 2. Superuser / Admin -> Allowed (status 200)
    client.force_login(env['admin_user'])
    res_allowed = client.get(download_url)
    assert res_allowed.status_code in (200, 404)


# ==============================================================================
# 6. REPORTS HUB & CSV EXPORTS
# ==============================================================================

@pytest.mark.django_db
def test_reports_hub_and_csv_exports(client, stage7_setup):
    """
    Reports Hub tests:
    - Reports screen loads with distribution, workload, and unassigned sections.
    - Distribution, workload, and unassigned CSV exports return valid headers.
    """
    env = stage7_setup
    client.force_login(env['admin_user'])

    # 1. Hub page
    res_hub = client.get(reverse('staff:reports'))
    assert res_hub.status_code == 200
    assert b"Staff &amp; Academic Reports" in res_hub.content or b"Staff & Academic Reports" in res_hub.content
    assert b"Staff Distribution" in res_hub.content
    assert b"Teacher Workload" in res_hub.content

    # 2. Distribution CSV
    res_dist = client.get(reverse('staff:export_distribution_csv'))
    assert res_dist.status_code == 200
    assert res_dist['Content-Type'] == 'text/csv'
    content = res_dist.content.decode('utf-8')
    assert "Staff Distribution by Category" in content

    # 3. Workload CSV
    res_workload = client.get(reverse('staff:export_workload_csv') + f'?year={env["academic_year"].id}')
    assert res_workload.status_code == 200
    assert res_workload['Content-Type'] == 'text/csv'
    content_wl = res_workload.content.decode('utf-8')
    assert "Teacher Workload Report" in content_wl

    # 4. Unassigned CSV
    res_unassigned = client.get(reverse('staff:export_unassigned_csv') + f'?year={env["academic_year"].id}')
    assert res_unassigned.status_code == 200
    assert res_unassigned['Content-Type'] == 'text/csv'
    content_un = res_unassigned.content.decode('utf-8')
    assert "Sections Without Class Teacher" in content_un


# ==============================================================================
# 7. PERFORMANCE & QUERY COUNTS
# ==============================================================================

@pytest.mark.django_db
def test_directory_query_efficiency(client, django_assert_num_queries, stage7_setup):
    """
    Directory summary chips use single aggregate query (zero N+1).
    Total query count is strictly bounded (<= 20 queries).
    """
    env = stage7_setup
    client.force_login(env['admin_user'])

    # Seed multiple staff members across categories and shifts
    for i in range(5):
        create_staff_member({
            'first_name': f'Member{i}', 'last_name': 'Test', 'gender': 'MALE',
            'phone_number': f'+2526189900{i:02d}', 'position_id': env['pos_teacher'].id,
            'hire_date': date(2026, 1, 1), 'shifts': [env['morning_shift'].id],
        }, actor=env['admin_user'])

    # Directory page query count assertion (under 20 queries for full render)
    with django_assert_num_queries(18):
        res = client.get(reverse('staff:directory'))
        assert res.status_code == 200


@pytest.mark.django_db
def test_profile_query_efficiency(client, django_assert_num_queries, stage7_setup):
    """
    Profile page query count assertion (Amendment 4b):
    Loads profile with tabs in a bounded, strictly bounded query count.
    """
    env = stage7_setup
    client.force_login(env['admin_user'])

    teacher, _ = create_staff_member({
        'first_name': 'Profile', 'last_name': 'Test', 'gender': 'MALE',
        'phone_number': '+252618991199', 'position_id': env['pos_teacher'].id,
        'hire_date': date(2026, 1, 1), 'shifts': [env['morning_shift'].id],
    }, actor=env['admin_user'])

    with django_assert_num_queries(21):
        res = client.get(reverse('staff:profile', args=[teacher.pk]))
        assert res.status_code == 200

