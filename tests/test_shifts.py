import pytest
from datetime import time, date
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.urls import reverse

from apps.academics.models import Shift, Section, AcademicYear, GradeLevel
from apps.academics.services import copy_sections_from_previous_year, archive_academic_entity
from apps.accounts.permissions import RoleCode
from apps.accounts.services import create_user_account
from apps.accounts.models import AuthEvent


@pytest.mark.django_db
def test_setup_initial_structure_shifts_idempotent():
    call_command('setup_initial_structure')
    morning = Shift.objects.get(code='MORNING')
    afternoon = Shift.objects.get(code='AFTERNOON')

    assert morning.name == 'Morning'
    assert morning.order == 1
    assert morning.is_active is True
    assert afternoon.name == 'Afternoon'
    assert afternoon.order == 2
    assert afternoon.is_active is True

    # Modify morning and deactivate afternoon to ensure edits are never overwritten
    morning.name = "Custom Early Shift"
    morning.save()
    afternoon.is_active = False
    afternoon.save()

    call_command('setup_initial_structure')
    morning.refresh_from_db()
    afternoon.refresh_from_db()

    assert morning.name == "Custom Early Shift"
    assert afternoon.is_active is False


@pytest.mark.django_db
def test_shift_code_immutable():
    shift = Shift.objects.create(name="Morning Shift", code="TEST_MORN", order=1)
    shift.code = "ALTERED_CODE"
    with pytest.raises(ValidationError, match="Shift code is immutable"):
        shift.clean()


@pytest.mark.django_db
def test_shift_times_validation():
    # End time earlier than or equal to start time
    shift_bad = Shift(name="Bad Times", code="BAD", start_time=time(13, 0), end_time=time(12, 0))
    with pytest.raises(ValidationError, match="End time must be later than start time"):
        shift_bad.clean()

    # Valid times
    shift_good = Shift(name="Good Times", code="GOOD", start_time=time(8, 0), end_time=time(12, 0))
    shift_good.clean()
    shift_good.save()
    assert shift_good.pk is not None

    # Empty times allowed
    shift_empty = Shift(name="Empty Times", code="EMPTY")
    shift_empty.clean()
    shift_empty.save()
    assert shift_empty.start_time is None
    assert shift_empty.end_time is None


@pytest.mark.django_db
def test_copy_sections_keeps_shift():
    y1 = AcademicYear.objects.create(name="2024-2025", start_date=date(2024, 9, 1), end_date=date(2025, 6, 30))
    y2 = AcademicYear.objects.create(name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 6, 30))
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)

    morn = Shift.objects.create(name="Morning", code="M1", order=1)
    aft = Shift.objects.create(name="Afternoon", code="A1", order=2)

    sec_morn = Section.objects.create(name="A", grade_level=grade, academic_year=y1, shift=morn, capacity=30)
    sec_aft = Section.objects.create(name="B", grade_level=grade, academic_year=y1, shift=aft, capacity=30)

    created = copy_sections_from_previous_year(y1.id, y2.id, preview_only=False)
    assert len(created) == 2

    sec_morn_cloned = Section.objects.get(academic_year=y2, name="A")
    sec_aft_cloned = Section.objects.get(academic_year=y2, name="B")

    assert sec_morn_cloned.shift == morn
    assert sec_aft_cloned.shift == aft


@pytest.mark.django_db
def test_shift_archive_blocker():
    year = AcademicYear.objects.create(name="2026-2027", start_date=date(2026, 9, 1), end_date=date(2027, 6, 30))
    grade = GradeLevel.objects.create(name="Grade 2", short_code="G2", order=2)
    shift = Shift.objects.create(name="Night", code="NIGHT", order=3)

    sec = Section.objects.create(name="A", grade_level=grade, academic_year=year, shift=shift, is_active=True)

    # Archiving shift with active section must be blocked
    with pytest.raises(ValidationError, match="referenced by active sections"):
        archive_academic_entity('shift', shift)

    # Deactivating section allows shift to be archived
    sec.is_active = False
    sec.save()

    archived_shift = archive_academic_entity('shift', shift)
    assert archived_shift.is_active is False


@pytest.mark.django_db
def test_shifts_crud_permissions_matrix(client, create_roles):
    admin = create_user_account(phone_number='+252619000001', email='admin@sh.com', password='Pass1234!', first_name='Admin', last_name='User', role_codes=[RoleCode.ADMIN], is_staff=True, must_change_password=False)
    head_teacher = create_user_account(phone_number='+252619000002', email='ht@sh.com', password='Pass1234!', first_name='Head', last_name='Teacher', role_codes=[RoleCode.HEAD_TEACHER], is_staff=True, must_change_password=False)
    teacher = create_user_account(phone_number='+252619000003', email='t@sh.com', password='Pass1234!', first_name='Teach', last_name='User', role_codes=[RoleCode.TEACHER], is_staff=True, must_change_password=False)
    registrar = create_user_account(phone_number='+252619000004', email='reg@sh.com', password='Pass1234!', first_name='Reg', last_name='User', role_codes=[RoleCode.REGISTRAR], is_staff=True, must_change_password=False)

    # Head Teacher can create shift
    client.force_login(head_teacher)
    create_res = client.post(reverse('academics:create_shift'), {
        'name': 'Evening Shift',
        'code': 'EVENING',
        'order': 3,
        'start_time': '16:00',
        'end_time': '20:00',
    })
    from django.contrib.messages import get_messages
    msgs = [m.message for m in get_messages(create_res.wsgi_request)]
    assert create_res.status_code == 302, msgs
    assert Shift.objects.filter(code='EVENING').exists(), msgs

    shift = Shift.objects.get(code='EVENING')

    # Teacher is forbidden from updating shift
    client.force_login(teacher)
    edit_res = client.post(reverse('academics:edit_shift', kwargs={'pk': shift.pk}), {
        'name': 'Hacked Shift',
        'order': 3,
    })
    assert edit_res.status_code == 403
    assert AuthEvent.objects.filter(event_type=AuthEvent.EVENT_PERMISSION_DENIED, user=teacher).exists()

    # Registrar is forbidden from archiving shift
    client.force_login(registrar)
    arch_res = client.post(reverse('academics:archive_shift', kwargs={'pk': shift.pk}))
    assert arch_res.status_code == 403

    # Admin can archive shift
    client.force_login(admin)
    arch_res = client.post(reverse('academics:archive_shift', kwargs={'pk': shift.pk}))
    assert arch_res.status_code == 302
    shift.refresh_from_db()
    assert shift.is_active is False
