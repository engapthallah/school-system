import pytest
from datetime import date
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.contrib.admin.sites import AdminSite
from django.db import IntegrityError, transaction

from apps.staff.models import (
    Position, StaffCategory, StaffCounter, StaffMember, StaffStatus,
    ClassTeacherAssignment, SubjectTeacherAssignment, StaffStatusChange
)
from apps.staff.admin import (
    PositionAdmin, StaffMemberAdmin, StaffCounterAdmin,
    StaffStatusChangeAdmin, ClassTeacherAssignmentAdmin, SubjectTeacherAssignmentAdmin
)
from apps.academics.models import AcademicYear, GradeLevel, Section, Subject, Shift
from apps.accounts.models import User
from apps.accounts.permissions import RoleCode


from django.test import RequestFactory


@pytest.mark.django_db
def test_setup_initial_staff_data_idempotent():
    call_command('setup_initial_staff_data')
    assert Position.objects.count() == 9

    ht = Position.objects.get(title='Head Teacher')
    assert ht.category.code == 'ADMINISTRATIVE'
    assert ht.default_role_code == RoleCode.HEAD_TEACHER

    teacher = Position.objects.get(title='Teacher')
    assert teacher.category.code == 'TEACHING'
    assert teacher.default_role_code == RoleCode.TEACHER

    driver = Position.objects.get(title='Driver')
    assert driver.category.code == 'SUPPORT'
    assert driver.default_role_code is None

    # Test edits never overwritten
    ht.order = 99
    ht.save()
    driver.is_active = False
    driver.save()

    call_command('setup_initial_staff_data')
    ht.refresh_from_db()
    driver.refresh_from_db()

    assert ht.order == 99
    assert driver.is_active is False


@pytest.mark.django_db
def test_position_default_role_cannot_be_admin():
    admin_cat, _ = StaffCategory.objects.get_or_create(code='ADMINISTRATIVE', defaults={'name': 'Administrative'})
    pos = Position(title="Super Chief", category=admin_cat, default_role_code=RoleCode.ADMIN)
    with pytest.raises(ValidationError, match="Position default role cannot be ADMIN"):
        pos.clean()


@pytest.mark.django_db
def test_staff_counter_atomic_sequence():
    num1 = StaffCounter.next_staff_number(year=2026)
    num2 = StaffCounter.next_staff_number(year=2026)
    num3 = StaffCounter.next_staff_number(year=2027)

    assert num1 == "STF-2026-0001"
    assert num2 == "STF-2026-0002"
    assert num3 == "STF-2027-0001"


@pytest.mark.django_db
def test_staff_member_constraints():
    teach_cat, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title="Math Teacher", category=teach_cat, default_role_code=RoleCode.TEACHER)
    user = User.objects.create_user(phone_number='+252618000001', password='Password123!', first_name='John', last_name='Doe')

    staff1 = StaffMember.objects.create(
        staff_number="STF-2026-0001",
        first_name="John",
        last_name="Doe",
        gender="MALE",
        phone_number="+252618000001",
        position=pos,
        hire_date=date(2026, 1, 1),
        user=user
    )
    assert staff1.pk is not None
    assert staff1.full_name == "John Doe"
    assert staff1.category.code == "TEACHING"

    # Duplicate staff_number raises IntegrityError
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            StaffMember.objects.create(
                staff_number="STF-2026-0001",
                first_name="Jane",
                last_name="Smith",
                gender="FEMALE",
                phone_number="+252618000002",
                position=pos,
                hire_date=date(2026, 1, 1),
            )

    # Linking same user to second staff member raises IntegrityError (OneToOne / partial unique)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            StaffMember.objects.create(
                staff_number="STF-2026-0002",
                first_name="Another",
                last_name="Staff",
                gender="MALE",
                phone_number="+252618000003",
                position=pos,
                hire_date=date(2026, 1, 1),
                user=user
            )


@pytest.mark.django_db
def test_staff_assignments_partial_unique_constraints():
    teach_cat, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title="Class Master", category=teach_cat, default_role_code=RoleCode.TEACHER)
    staff1 = StaffMember.objects.create(
        staff_number="STF-2026-0010", first_name="T1", last_name="Teacher", gender="MALE",
        phone_number="+252618000010", position=pos, hire_date=date(2026, 1, 1)
    )
    staff2 = StaffMember.objects.create(
        staff_number="STF-2026-0011", first_name="T2", last_name="Teacher", gender="FEMALE",
        phone_number="+252618000011", position=pos, hire_date=date(2026, 1, 1)
    )
    admin_user = User.objects.create_user(phone_number='+252618000099', password='Password123!', first_name='Admin', last_name='User')

    year = AcademicYear.objects.create(name="2026-2027", start_date=date(2026, 9, 1), end_date=date(2027, 6, 30))
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    shift = Shift.objects.create(name="Morning", code="MORN", order=1)
    section = Section.objects.create(name="A", grade_level=grade, academic_year=year, shift=shift)
    subject = Subject.objects.create(name="Science", code="SCI")

    # 1. Class Teacher Assignment
    cta1 = ClassTeacherAssignment.objects.create(
        section=section, staff=staff1, start_date=date.today(), is_active=True, created_by=admin_user
    )
    assert cta1.pk is not None

    # Cannot have a second active class teacher on the same section
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            ClassTeacherAssignment.objects.create(
                section=section, staff=staff2, start_date=date.today(), is_active=True, created_by=admin_user
            )

    # Deactivating the first allows a new active one
    cta1.is_active = False
    cta1.save()

    cta2 = ClassTeacherAssignment.objects.create(
        section=section, staff=staff2, start_date=date.today(), is_active=True, created_by=admin_user
    )
    assert cta2.pk is not None

    # 2. Subject Teacher Assignment
    sta1 = SubjectTeacherAssignment.objects.create(
        section=section, subject=subject, staff=staff1, start_date=date.today(), is_active=True, created_by=admin_user
    )
    assert sta1.pk is not None

    # Cannot have a second active teacher for the same (section, subject)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            SubjectTeacherAssignment.objects.create(
                section=section, subject=subject, staff=staff2, start_date=date.today(), is_active=True, created_by=admin_user
            )

    # Deactivating sta1 allows sta2
    sta1.is_active = False
    sta1.save()

    sta2 = SubjectTeacherAssignment.objects.create(
        section=section, subject=subject, staff=staff2, start_date=date.today(), is_active=True, created_by=admin_user
    )
    assert sta2.pk is not None


@pytest.mark.django_db
def test_staff_admin_readonly():
    site = AdminSite()
    req = RequestFactory().get('/admin/')

    for model, admin_cls in [
        (Position, PositionAdmin),
        (StaffCounter, StaffCounterAdmin),
        (StaffMember, StaffMemberAdmin),
        (StaffStatusChange, StaffStatusChangeAdmin),
        (ClassTeacherAssignment, ClassTeacherAssignmentAdmin),
        (SubjectTeacherAssignment, SubjectTeacherAssignmentAdmin),
    ]:
        ma = admin_cls(model, site)
        assert ma.has_add_permission(req) is False
        assert ma.has_change_permission(req) is False
        assert ma.has_delete_permission(req) is False
        assert 'delete_selected' not in ma.get_actions(req)
