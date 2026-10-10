import threading
import pytest
from datetime import date
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import connection, transaction

from apps.staff.models import (
    Position, StaffCategory, StaffCounter, StaffMember, StaffStatus,
    SeparationReason, StaffStatusChange, ClassTeacherAssignment, SubjectTeacherAssignment
)
from apps.staff.services import (
    create_staff_member, update_staff_member, update_staff_status,
    create_login_for_staff, change_staff_roles, rehire_staff,
    archive_staff_member, DuplicateStaffError
)
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject
from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.accounts.services import create_user_account
from apps.core.models import AuditEvent


@pytest.fixture
def staff_setup(db, create_roles):
    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    cat_supp, _ = StaffCategory.objects.get_or_create(code='SUPPORT', defaults={'name': 'Support'})
    pos_teacher = Position.objects.create(
        title="Teacher", category=cat_teach, default_role_code=RoleCode.TEACHER, order=1
    )
    pos_support = Position.objects.create(
        title="Security Guard", category=cat_supp, default_role_code=None, order=2
    )
    admin_user = create_user_account(
        phone_number="+252618999001", email="admin@test.com", password="Password123!",
        first_name="Admin", last_name="User", role_codes=[RoleCode.ADMIN], is_staff=True, must_change_password=False
    )
    ht_user = create_user_account(
        phone_number="+252618999002", email="ht@test.com", password="Password123!",
        first_name="Head", last_name="Teacher", role_codes=[RoleCode.HEAD_TEACHER], is_staff=True, must_change_password=False
    )
    morning_shift = Shift.objects.create(name="Morning", code="MORN", order=1)

    return {
        'pos_teacher': pos_teacher,
        'pos_support': pos_support,
        'admin_user': admin_user,
        'ht_user': ht_user,
        'morning_shift': morning_shift,
    }


@pytest.mark.django_db
def test_create_staff_member_success_and_audit(staff_setup):
    admin = staff_setup['admin_user']
    pos = staff_setup['pos_teacher']
    shift = staff_setup['morning_shift']

    data = {
        'first_name': 'Ali',
        'last_name': 'Warsame',
        'gender': 'MALE',
        'date_of_birth': date(1985, 3, 15),
        'phone_number': '615112233',  # Will be normalized using SO region
        'position_id': pos.id,
        'shift_ids': [shift.id],
        'hire_date': date(2026, 2, 1),
    }

    staff, temp_pwd = create_staff_member(data, actor=admin)
    assert staff.staff_number == "STF-2026-0001"
    assert staff.phone_number == "+252615112233"
    assert staff.shifts.count() == 1
    assert staff.status == StaffStatus.ACTIVE
    assert temp_pwd is None  # No login created

    # Verify AuditEvent
    audit = AuditEvent.objects.filter(event_type='STAFF_CREATED', object_id=str(staff.id)).first()
    assert audit is not None
    assert audit.actor == admin
    assert audit.metadata['staff_number'] == staff.staff_number


@pytest.mark.django_db
def test_duplicate_staff_detection_and_acknowledgement(staff_setup):
    admin = staff_setup['admin_user']
    pos = staff_setup['pos_teacher']

    data1 = {
        'first_name': 'Hassan',
        'last_name': 'Farah',
        'gender': 'MALE',
        'date_of_birth': date(1990, 1, 1),
        'phone_number': '+252615223344',
        'position_id': pos.id,
        'hire_date': date(2026, 1, 1),
    }
    staff1, _ = create_staff_member(data1, actor=admin)

    # Attempting to create duplicate with same phone
    data2 = {
        'first_name': 'Different',
        'last_name': 'Person',
        'gender': 'FEMALE',
        'phone_number': '+252615223344',
        'position_id': pos.id,
        'hire_date': date(2026, 1, 1),
    }
    with pytest.raises(DuplicateStaffError) as exc_info:
        create_staff_member(data2, actor=admin, acknowledged_duplicates=False)
    assert "Matching phone number" in str(exc_info.value)

    # Now acknowledge duplicate
    staff2, _ = create_staff_member(data2, actor=admin, acknowledged_duplicates=True)
    assert staff2.pk is not None

    # Verify duplicate acknowledgement audit row
    ack_audit = AuditEvent.objects.filter(event_type='STAFF_DUPLICATE_ACKNOWLEDGED', object_id=str(staff2.id)).first()
    assert ack_audit is not None


@pytest.mark.django_db
def test_update_staff_member_and_sensitive_permissions(staff_setup):
    admin = staff_setup['admin_user']
    ht = staff_setup['ht_user']
    pos = staff_setup['pos_teacher']

    data = {
        'first_name': 'Khadija',
        'last_name': 'Adan',
        'gender': 'FEMALE',
        'phone_number': '+252615334455',
        'position_id': pos.id,
        'national_id_number': 'ORIGINAL-ID',
        'emergency_contact_name': 'Brother',
        'hire_date': date(2026, 1, 1),
    }
    staff, _ = create_staff_member(data, actor=admin)

    # Head teacher updates emergency contact (allowed), but tries to alter national ID (not allowed)
    update_data_ht = {
        'emergency_contact_name': 'Uncle',
        'national_id_number': 'TAMPERED-ID',
    }
    update_staff_member(staff, update_data_ht, actor=ht)
    staff.refresh_from_db()
    assert staff.emergency_contact_name == 'Uncle'
    assert staff.national_id_number == 'ORIGINAL-ID'  # Unchanged!

    # Admin updates national ID (allowed)
    update_data_admin = {'national_id_number': 'ADMIN-UPDATED-ID'}
    update_staff_member(staff, update_data_admin, actor=admin)
    staff.refresh_from_db()
    assert staff.national_id_number == 'ADMIN-UPDATED-ID'


@pytest.mark.django_db
def test_staff_status_transitions(staff_setup):
    admin = staff_setup['admin_user']
    pos = staff_setup['pos_teacher']

    staff, _ = create_staff_member({
        'first_name': 'Sahra', 'last_name': 'Omar', 'gender': 'FEMALE',
        'phone_number': '+252615445566', 'position_id': pos.id, 'hire_date': date(2026, 1, 1)
    }, actor=admin)

    # ACTIVE -> ON_LEAVE -> SUSPENDED -> ACTIVE
    update_staff_status(staff, StaffStatus.ON_LEAVE, reason="Medical leave", actor=admin)
    assert staff.status == StaffStatus.ON_LEAVE

    update_staff_status(staff, StaffStatus.SUSPENDED, reason="Investigation", actor=admin)
    assert staff.status == StaffStatus.SUSPENDED

    update_staff_status(staff, StaffStatus.ACTIVE, reason="Cleared", actor=admin)
    assert staff.status == StaffStatus.ACTIVE

    # Disallowed: empty reason
    with pytest.raises(ValidationError, match="reason must be provided"):
        update_staff_status(staff, StaffStatus.ON_LEAVE, reason="", actor=admin)

    # Move to RESIGNED requires separation reason
    with pytest.raises(ValidationError, match="separation reason is required"):
        update_staff_status(staff, StaffStatus.RESIGNED, reason="Left school", actor=admin, separation_reason=None)

    update_staff_status(
        staff, StaffStatus.RESIGNED, reason="Resigned to move",
        actor=admin, separation_reason=SeparationReason.RESIGNED
    )
    assert staff.status == StaffStatus.RESIGNED
    assert staff.end_date == date.today()

    # Disallowed: directly transitioning RESIGNED -> ACTIVE
    with pytest.raises(ValidationError, match="only be reactivated through the Admin Rehire"):
        update_staff_status(staff, StaffStatus.ACTIVE, reason="Come back", actor=admin)


@pytest.mark.django_db
def test_left_status_cascades_assignments_and_login(staff_setup):
    admin = staff_setup['admin_user']
    pos = staff_setup['pos_teacher']

    # Create staff with login
    staff, _ = create_staff_member({
        'first_name': 'Tariq', 'last_name': 'Teacher', 'gender': 'MALE',
        'phone_number': '+252615556677', 'position_id': pos.id, 'hire_date': date(2026, 1, 1)
    }, actor=admin)
    user, _ = create_login_for_staff(staff, roles=[RoleCode.TEACHER], actor=admin)
    assert staff.user is not None
    assert staff.user.is_active is True

    # Assign to section as class teacher and subject teacher
    year = AcademicYear.objects.create(name="2026-2027", start_date=date(2026, 9, 1), end_date=date(2027, 6, 30))
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    shift = Shift.objects.create(name="Morning", code="M1", order=1)
    sec = Section.objects.create(name="A", grade_level=grade, academic_year=year, shift=shift)
    subj = Subject.objects.create(name="Math", code="MTH")

    cta = ClassTeacherAssignment.objects.create(section=sec, staff=staff, is_active=True, created_by=admin)
    sta = SubjectTeacherAssignment.objects.create(section=sec, subject=subj, staff=staff, is_active=True, created_by=admin)

    # Transition to RESIGNED
    update_staff_status(staff, StaffStatus.RESIGNED, reason="Relocation", actor=admin, separation_reason=SeparationReason.RESIGNED)

    # Verify assignments ended
    cta.refresh_from_db()
    sta.refresh_from_db()
    assert cta.is_active is False
    assert cta.end_date == date.today()
    assert sta.is_active is False
    assert sta.end_date == date.today()

    # Verify user login deactivated
    user.refresh_from_db()
    assert user.is_active is False


@pytest.mark.django_db
def test_create_login_and_roles_management(staff_setup):
    admin = staff_setup['admin_user']
    ht = staff_setup['ht_user']
    pos = staff_setup['pos_teacher']

    staff, _ = create_staff_member({
        'first_name': 'Zaynab', 'last_name': 'Ali', 'gender': 'FEMALE',
        'phone_number': '+252615667788', 'position_id': pos.id, 'hire_date': date(2026, 1, 1)
    }, actor=admin)

    # Non-admin cannot create login
    with pytest.raises(PermissionDenied):
        create_login_for_staff(staff, roles=[RoleCode.TEACHER], actor=ht)

    # Admin creates login
    user, temp_pwd = create_login_for_staff(staff, roles=[RoleCode.TEACHER], actor=admin)
    assert user.phone_number == staff.phone_number
    assert user.must_change_password is True
    assert temp_pwd is not None
    assert staff.user == user

    # Second login for same staff is refused
    with pytest.raises(ValidationError, match="already has a login account"):
        create_login_for_staff(staff, roles=[RoleCode.TEACHER], actor=admin)

    # Changing roles
    change_staff_roles(staff, roles=[RoleCode.TEACHER, RoleCode.HEAD_TEACHER], actor=admin)
    user.refresh_from_db()
    user_roles = set(user.roles.values_list('code', flat=True))
    assert RoleCode.HEAD_TEACHER in user_roles


@pytest.mark.django_db
def test_create_login_existing_phone_conflict(staff_setup):
    admin = staff_setup['admin_user']
    pos = staff_setup['pos_teacher']

    # Existing user with phone
    existing = create_user_account(
        phone_number="+252615778899", email="existing@test.com", password="Password123!",
        first_name="Parent", last_name="User", role_codes=[RoleCode.PARENT], must_change_password=False
    )

    staff, _ = create_staff_member({
        'first_name': 'Omar', 'last_name': 'ParentTeacher', 'gender': 'MALE',
        'phone_number': '+252615778899', 'position_id': pos.id, 'hire_date': date(2026, 1, 1)
    }, actor=admin, acknowledged_duplicates=True)

    # Attempting to create login without confirmed_user_id prompts conflict details
    prompt, temp_pwd = create_login_for_staff(staff, roles=[RoleCode.TEACHER], actor=admin)
    assert prompt.get('conflict') is True
    assert prompt.get('existing_user_id') == str(existing.id)
    assert temp_pwd is None
    assert staff.user is None

    # Providing confirmed_user_id links the account safely
    linked_user, _ = create_login_for_staff(staff, roles=[RoleCode.TEACHER], actor=admin, confirmed_user_id=str(existing.id))
    staff.refresh_from_db()
    assert staff.user == existing
    assert RoleCode.TEACHER in set(existing.roles.values_list('code', flat=True))


@pytest.mark.django_db
def test_rehire_and_archive_rules(staff_setup):
    admin = staff_setup['admin_user']
    ht = staff_setup['ht_user']
    pos = staff_setup['pos_teacher']

    staff, _ = create_staff_member({
        'first_name': 'Farah', 'last_name': 'Ismail', 'gender': 'MALE',
        'phone_number': '+252615889900', 'position_id': pos.id, 'hire_date': date(2025, 1, 1)
    }, actor=admin)

    # Non-admin cannot archive
    with pytest.raises(PermissionDenied):
        archive_staff_member(staff, actor=ht, reason="Mistake")

    # Mark as RESIGNED, then rehire
    update_staff_status(staff, StaffStatus.RESIGNED, reason="Moved", actor=admin, separation_reason=SeparationReason.RESIGNED)
    rehire_staff(staff, hire_date=date(2026, 9, 1), reason="Returned to school", actor=admin)
    staff.refresh_from_db()
    assert staff.status == StaffStatus.ACTIVE
    assert staff.hire_date == date(2026, 9, 1)
    assert staff.end_date is None

    # Cannot archive staff with history / assignments / login
    user, _ = create_login_for_staff(staff, roles=[RoleCode.TEACHER], actor=admin)
    with pytest.raises(ValidationError, match="has a login account"):
        archive_staff_member(staff, actor=admin, reason="Delete")


@pytest.mark.django_db(transaction=True)
def test_atomic_unique_staff_number_concurrency():
    """Verify concurrent staff creation generates atomic sequential numbers without collision."""
    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title="Con Teacher", category=cat_teach, default_role_code=RoleCode.TEACHER)
    admin = User.objects.create_user(phone_number='+252618999999', password='Password123!', first_name='A', last_name='U')

    results = []
    errors = []

    def create_worker(index):
        django_connection = connection
        django_connection.close()
        try:
            staff, _ = create_staff_member({
                'first_name': f'Worker{index}',
                'last_name': 'Test',
                'gender': 'MALE',
                'phone_number': f'+252619999{index:03d}',
                'position_id': pos.id,
                'hire_date': date(2026, 1, 1)
            }, actor=admin)
            results.append(staff.staff_number)
        except Exception as e:
            errors.append(e)
        finally:
            connection.close()

    threads = [threading.Thread(target=create_worker, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(errors) == 0
    assert len(results) == 10
    assert len(set(results)) == 10  # All 10 are completely unique!
