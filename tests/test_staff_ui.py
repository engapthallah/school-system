import pytest
from django.urls import reverse
from django.utils import timezone
from apps.accounts.models import RoleCode, AuthEvent
from apps.accounts.services import create_user_account
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject, GradeLevelSubject
from apps.staff.models import (
    Position, StaffCategory, StaffMember, StaffStatus,
    ClassTeacherAssignment, SubjectTeacherAssignment
)
from apps.staff.services import create_staff_member, assign_class_teacher


@pytest.fixture
def ui_setup(db, create_roles):
    today = timezone.localdate()
    year = AcademicYear.objects.create(
        name=f"AY {today.year}",
        start_date=today.replace(month=1, day=1),
        end_date=today.replace(month=12, day=31),
        is_current=True
    )
    shift_m, _ = Shift.objects.get_or_create(code="MORNING", defaults={'name': "Morning", 'order': 1})
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    sec = Section.objects.create(grade_level=grade, academic_year=year, name="1-A", shift=shift_m)

    math = Subject.objects.create(name="Math", code="MATH1")
    GradeLevelSubject.objects.create(grade_level=grade, subject=math)

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    cat_supp, _ = StaffCategory.objects.get_or_create(code='SUPPORT', defaults={'name': 'Support'})
    pos_teacher = Position.objects.create(
        title="Teacher", category=cat_teach, default_role_code=RoleCode.TEACHER, order=1
    )
    pos_guard = Position.objects.create(
        title="Guard", category=cat_supp, default_role_code=None, order=2
    )

    admin = create_user_account(
        phone_number="+252615999101", first_name="Admin", last_name="Boss",
        password="ValidPassword123!", role_codes=[RoleCode.ADMIN], must_change_password=False, is_staff=True
    )
    ht = create_user_account(
        phone_number="+252615999102", first_name="Head", last_name="Teacher",
        password="ValidPassword123!", role_codes=[RoleCode.HEAD_TEACHER], must_change_password=False, is_staff=True
    )
    registrar = create_user_account(
        phone_number="+252615999103", first_name="Reg", last_name="Istrar",
        password="ValidPassword123!", role_codes=[RoleCode.REGISTRAR], must_change_password=False
    )
    accountant = create_user_account(
        phone_number="+252615999104", first_name="Acc", last_name="Ountant",
        password="ValidPassword123!", role_codes=[RoleCode.ACCOUNTANT], must_change_password=False
    )
    parent = create_user_account(
        phone_number="+252615999105", first_name="Par", last_name="Ent",
        password="ValidPassword123!", role_codes=[RoleCode.PARENT], must_change_password=False
    )
    teacher_user = create_user_account(
        phone_number="+252615999106", first_name="Teach", last_name="Er",
        password="ValidPassword123!", role_codes=[RoleCode.TEACHER], must_change_password=False
    )

    staff_teacher, _ = create_staff_member({
        'first_name': 'Teach', 'last_name': 'Er', 'gender': 'MALE',
        'phone_number': '+252615999106', 'position': pos_teacher.id,
        'shifts': [shift_m.id], 'hire_date': '2026-01-01',
    }, actor=admin)
    staff_teacher.user = teacher_user
    staff_teacher.save()

    assign_class_teacher(sec, staff_teacher, actor=admin)

    return {
        'year': year,
        'shift_m': shift_m,
        'grade': grade,
        'sec': sec,
        'math': math,
        'pos_teacher': pos_teacher,
        'pos_guard': pos_guard,
        'admin': admin,
        'ht': ht,
        'registrar': registrar,
        'accountant': accountant,
        'parent': parent,
        'teacher_user': teacher_user,
        'staff_teacher': staff_teacher,
    }


def test_staff_directory_view_and_permissions(client, db, ui_setup):
    env = ui_setup

    # 1. Admin allowed
    client.force_login(env['admin'])
    res = client.get(reverse('staff:directory'))
    assert res.status_code == 200
    assert b"Staff Directory" in res.content
    assert env['staff_teacher'].full_name.encode() in res.content

    # 2. Head Teacher allowed
    client.force_login(env['ht'])
    res_ht = client.get(reverse('staff:directory'))
    assert res_ht.status_code == 200

    # 3. HTMX request returns partial
    res_htmx = client.get(reverse('staff:directory'), HTTP_HX_REQUEST='true')
    assert res_htmx.status_code == 200
    assert b"<table" in res_htmx.content

    # 4. Denied roles: Registrar, Accountant, Parent, Teacher (denied on directory)
    for user in [env['registrar'], env['accountant'], env['parent'], env['teacher_user']]:
        client.force_login(user)
        res_denied = client.get(reverse('staff:directory'))
        assert res_denied.status_code == 403
        assert AuthEvent.objects.filter(user=user, event_type=AuthEvent.EVENT_PERMISSION_DENIED).exists()


def test_staff_csv_export(client, db, ui_setup):
    env = ui_setup

    # Admin exports CSV
    client.force_login(env['admin'])
    res = client.get(reverse('staff:export_csv'))
    assert res.status_code == 200
    assert res['Content-Type'] == 'text/csv'
    content = res.content.decode()
    assert "Staff Number,First Name,Last Name" in content
    assert env['staff_teacher'].staff_number in content

    # Denied role
    client.force_login(env['registrar'])
    res_denied = client.get(reverse('staff:export_csv'))
    assert res_denied.status_code == 403


def test_staff_profile_and_sensitive_masking(client, db, ui_setup):
    env = ui_setup
    staff = env['staff_teacher']
    staff.national_id_number = "SOM-NID-999888"
    staff.internal_notes = "Secret administrative note"
    staff.save()

    # 1. Admin sees full national ID and internal notes
    client.force_login(env['admin'])
    res_admin = client.get(reverse('staff:profile', kwargs={'pk': staff.id}))
    assert res_admin.status_code == 200
    assert b"SOM-NID-999888" in res_admin.content
    assert b"Secret administrative note" in res_admin.content

    # 2. Head Teacher sees MASKED national ID and internal notes
    client.force_login(env['ht'])
    res_ht = client.get(reverse('staff:profile', kwargs={'pk': staff.id}))
    assert res_ht.status_code == 200
    assert b"SOM-NID-999888" not in res_ht.content
    assert b"888" in res_ht.content  # Last 3 characters
    assert b"Secret administrative note" in res_ht.content

    # 3. Teacher viewing OWN profile: sees own data but NOT internal notes
    client.force_login(env['teacher_user'])
    res_own = client.get(reverse('staff:profile', kwargs={'pk': staff.id}))
    assert res_own.status_code == 200
    assert b"Secret administrative note" not in res_own.content

    # 4. Teacher viewing ANOTHER staff member's profile is DENIED (403 + AuthEvent)
    other_staff, _ = create_staff_member({
        'first_name': 'Other', 'last_name': 'Person', 'gender': 'FEMALE',
        'phone_number': '+252615999199', 'position': env['pos_guard'].id,
        'hire_date': '2026-01-01',
    }, actor=env['admin'])

    res_other = client.get(reverse('staff:profile', kwargs={'pk': other_staff.id}))
    assert res_other.status_code == 403
    assert AuthEvent.objects.filter(user=env['teacher_user'], event_type=AuthEvent.EVENT_PERMISSION_DENIED).exists()


def test_assignments_view_and_teacher_pages(client, db, ui_setup):
    env = ui_setup

    # 1. Assignments screen for Admin
    client.force_login(env['admin'])
    res = client.get(reverse('staff:assignments'))
    assert res.status_code == 200
    assert b"Teacher Assignments" in res.content
    assert env['sec'].name.encode() in res.content

    # 2. Assignments screen for Head Teacher
    client.force_login(env['ht'])
    res_ht = client.get(reverse('staff:assignments'))
    assert res_ht.status_code == 200

    # 3. Assignments screen denied for Registrar and Teacher
    for user in [env['registrar'], env['teacher_user']]:
        client.force_login(user)
        assert client.get(reverse('staff:assignments')).status_code == 403

    # 4. Teacher My Classes page
    client.force_login(env['teacher_user'])
    res_mc = client.get(reverse('staff:my_classes'))
    assert res_mc.status_code == 200
    assert b"My Assigned Classes" in res_mc.content
    assert env['sec'].name.encode() in res_mc.content

    # 5. Teacher My Profile redirect
    res_mp = client.get(reverse('staff:my_profile'))
    assert res_mp.status_code == 302
    assert reverse('staff:profile', kwargs={'pk': env['staff_teacher'].id}) in res_mp.url
