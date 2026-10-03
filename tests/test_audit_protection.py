"""Task 4 tests: PROTECT user foreign keys, user deactivation, UserAdmin delete guards, and migration ordering."""
import pytest
from django.contrib.admin.sites import AdminSite
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.db.models import ProtectedError

from apps.accounts.admin import UserAdmin
from apps.accounts.models import AuthEvent, User
from apps.accounts.services import deactivate_user
from apps.core.models import AuditEvent
from apps.students.models import (
    CapacityOverrideRequest,
    Enrollment,
    PromotionRun,
    Student,
    StudentDocument,
    StudentStatusChange,
)


@pytest.fixture
def sample_user(db):
    return User.objects.create_user(
        phone_number='+252619000101',
        password='Password123!',
        first_name='Audit',
        last_name='User'
    )


@pytest.fixture
def staff_actor(db):
    return User.objects.create_user(
        phone_number='+252619000102',
        password='Password123!',
        first_name='Staff',
        last_name='Actor'
    )


def test_user_instance_and_queryset_delete_with_audit_event_raises_protected_error(sample_user):
    """Deleting a user that has AuditEvent rows raises ProtectedError for both instance.delete() and queryset.delete()."""
    audit = AuditEvent.objects.create(
        event_type='TEST_AUDIT_ACTION',
        actor=sample_user,
        object_type='TestObject',
        object_id='123',
        metadata={'info': 'test'}
    )

    # 1. instance.delete() must fail and preserve rows
    with pytest.raises(ProtectedError):
        sample_user.delete()

    assert User.objects.filter(id=sample_user.id).exists()
    audit.refresh_from_db()
    assert audit.actor_id == sample_user.id

    # 2. queryset.delete() must fail and preserve rows
    with pytest.raises(ProtectedError):
        User.objects.filter(id=sample_user.id).delete()

    assert User.objects.filter(id=sample_user.id).exists()
    audit.refresh_from_db()
    assert audit.actor_id == sample_user.id


def test_user_instance_and_queryset_delete_with_auth_event_raises_protected_error(sample_user):
    """Deleting a user that has AuthEvent rows raises ProtectedError for both instance.delete() and queryset.delete()."""
    auth_ev = AuthEvent.objects.create(
        user=sample_user,
        event_type=AuthEvent.EVENT_LOGIN_SUCCESS,
        username_or_phone_attempted=sample_user.phone_number,
        ip_address='127.0.0.1'
    )

    # 1. instance.delete()
    with pytest.raises(ProtectedError):
        sample_user.delete()

    assert User.objects.filter(id=sample_user.id).exists()
    auth_ev.refresh_from_db()
    assert auth_ev.user_id == sample_user.id

    # 2. queryset.delete()
    with pytest.raises(ProtectedError):
        User.objects.filter(id=sample_user.id).delete()

    assert User.objects.filter(id=sample_user.id).exists()
    auth_ev.refresh_from_db()
    assert auth_ev.user_id == sample_user.id


@pytest.fixture
def academic_setup(db):
    from apps.academics.models import AcademicYear, GradeLevel, Section
    year = AcademicYear.objects.create(name='2026-2027', start_date='2026-09-01', end_date='2027-06-30')
    grade = GradeLevel.objects.create(name='Grade 1', short_code='G1', order=1, min_age_years=6, max_age_years=8)
    section = Section.objects.create(name='A', grade_level=grade, academic_year=year, capacity=35)
    return {'year': year, 'grade': grade, 'section': section}


def test_user_delete_with_domain_action_foreign_keys_raises_protected_error(sample_user, academic_setup):
    """Staff action foreign keys (StudentStatusChange, CapacityOverrideRequest, StudentDocument, Enrollment, PromotionRun) are PROTECT."""
    student = Student.objects.create(
        first_name="Test",
        last_name="Child",
        date_of_birth="2016-01-01",
        gender="MALE"
    )

    # StudentStatusChange.actor
    status_change = StudentStatusChange.objects.create(
        student=student,
        old_status='APPLICANT',
        new_status='ACTIVE',
        actor=sample_user
    )
    with pytest.raises(ProtectedError):
        sample_user.delete()
    status_change.delete()

    # StudentDocument.uploaded_by
    doc = StudentDocument.objects.create(
        student=student,
        document_type='OTHER',
        original_filename='test.pdf',
        uploaded_by=sample_user
    )
    with pytest.raises(ProtectedError):
        sample_user.delete()
    doc.delete()

    # CapacityOverrideRequest.requested_by
    req = CapacityOverrideRequest.objects.create(
        student=student,
        section=academic_setup['section'],
        academic_year=academic_setup['year'],
        requested_by=sample_user,
        reason='Testing protect'
    )
    with pytest.raises(ProtectedError):
        sample_user.delete()
    req.delete()

    # CapacityOverrideRequest.decided_by
    decide_user = User.objects.create_user(phone_number='+252619000103', password='Password123!', first_name='Dec', last_name='Ider')
    req2 = CapacityOverrideRequest.objects.create(
        student=student,
        section=academic_setup['section'],
        academic_year=academic_setup['year'],
        requested_by=sample_user,
        decided_by=decide_user,
        status='APPROVED',
        reason='Testing protect'
    )
    with pytest.raises(ProtectedError):
        decide_user.delete()
    req2.delete()
    decide_user.delete()

    # Enrollment.capacity_override_by
    override_staff = User.objects.create_user(phone_number='+252619000104', password='Password123!', first_name='Over', last_name='Rider')
    enrollment = Enrollment.objects.create(
        student=student,
        section=academic_setup['section'],
        academic_year=academic_setup['year'],
        start_date='2026-09-01',
        capacity_override_by=override_staff,
        capacity_override_reason='Over cap'
    )
    with pytest.raises(ProtectedError):
        override_staff.delete()
    enrollment.delete()
    override_staff.delete()

    # PromotionRun.executed_by
    year2 = academic_setup['year']
    from apps.academics.models import AcademicYear
    next_year = AcademicYear.objects.create(name='2027-2028', start_date='2027-09-01', end_date='2028-06-30')
    promo = PromotionRun.objects.create(
        source_year=year2,
        target_year=next_year,
        executed_by=sample_user
    )
    with pytest.raises(ProtectedError):
        sample_user.delete()
    promo.delete()


def test_deactivate_user_service_and_audit_event(sample_user, staff_actor):
    """deactivate_user sets is_active=False and records an AuditEvent."""
    assert sample_user.is_active is True

    deactivated = deactivate_user(sample_user, actor=staff_actor, reason="Employee resigned")

    assert deactivated.is_active is False
    sample_user.refresh_from_db()
    assert sample_user.is_active is False

    audit_row = AuditEvent.objects.filter(
        event_type='USER_DEACTIVATED',
        object_type='User',
        object_id=str(sample_user.id)
    ).first()
    assert audit_row is not None
    assert audit_row.actor_id == staff_actor.id
    assert audit_row.metadata.get('reason') == "Employee resigned"
    assert audit_row.metadata.get('phone_number') == sample_user.phone_number


def test_user_admin_no_delete_permission_and_no_delete_selected_action(rf, admin_user):
    """UserAdmin provides no delete permission and removes delete_selected action."""
    site = AdminSite()
    user_admin = UserAdmin(User, site)

    request = rf.get('/admin/accounts/user/')
    request.user = admin_user

    assert user_admin.has_delete_permission(request=request) is False
    assert user_admin.has_delete_permission(request=request, obj=admin_user) is False

    actions = user_admin.get_actions(request=request)
    assert 'delete_selected' not in actions


def test_migration_order_core_0002_depends_on_accounts_0002():
    """MigrationLoader graph proves accounts.0002 is in the forwards dependency plan of core.0002."""
    loader = MigrationLoader(connection)
    core_key = ('core', '0002_append_only_triggers')
    accounts_key = ('accounts', '0002_migrate_non_auth_audit_events')

    assert core_key in loader.graph.nodes
    assert accounts_key in loader.graph.nodes

    # accounts.0002 must be an explicit dependency of core.0002
    core_node = loader.graph.node_map[core_key]
    parent_keys = [parent.key for parent in core_node.parents]
    assert accounts_key in parent_keys

    # In the forwards plan to apply core.0002, accounts.0002 must be applied prior to core.0002
    plan = loader.graph.forwards_plan(core_key)
    assert accounts_key in plan
    assert plan.index(accounts_key) < plan.index(core_key)
