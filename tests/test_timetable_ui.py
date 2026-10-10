import pytest
from datetime import time
from django.urls import reverse
from django.test import Client
from django.utils import timezone
from apps.accounts.models import RoleCode, AuthEvent
from apps.accounts.services import create_user_account
from apps.core.models import AuditEvent
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject, GradeLevelSubject
from apps.staff.models import Position, StaffCategory, StaffMember, StaffStatus, ClassTeacherAssignment, SubjectTeacherAssignment
from apps.staff.services import create_staff_member, assign_class_teacher, assign_subject_teacher
from apps.timetable.models import TeachingDay, Period, PeriodKind, TimetableEntry
from apps.timetable.services import place_entry


@pytest.fixture
def timetable_ui_setup(db, create_roles):
    today = timezone.localdate()
    year = AcademicYear.objects.create(
        name=f"AY {today.year}",
        start_date=today.replace(month=1, day=1),
        end_date=today.replace(month=12, day=31),
        is_current=True
    )
    shift_m, _ = Shift.objects.get_or_create(
        code="MORNING",
        defaults={
            'name': "Morning",
            'order': 1,
            'is_active': True,
        }
    )
    shift_m.start_time = time(7, 30)
    shift_m.end_time = time(12, 30)
    shift_m.is_active = True
    shift_m.save()
    grade1 = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    sec_1a = Section.objects.create(grade_level=grade1, academic_year=year, name="1-A", shift=shift_m)
    sec_1b = Section.objects.create(grade_level=grade1, academic_year=year, name="1-B", shift=shift_m)

    math = Subject.objects.create(name="=SUM(A1:A10)", code="MATH")  # formula injection test
    english = Subject.objects.create(name="English", code="ENG")
    GradeLevelSubject.objects.create(grade_level=grade1, subject=math)
    GradeLevelSubject.objects.create(grade_level=grade1, subject=english)

    for w in range(5):
        TeachingDay.objects.update_or_create(weekday=w, defaults={'order': w, 'is_teaching': True})

    p1 = Period.objects.create(shift=shift_m, name="P1", order=1, start_time=time(7, 30), end_time=time(8, 15), kind=PeriodKind.LESSON)
    p2 = Period.objects.create(shift=shift_m, name="P2", order=2, start_time=time(8, 15), end_time=time(9, 0), kind=PeriodKind.LESSON)

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos_teacher = Position.objects.create(
        title="Teacher", category=cat_teach, default_role_code=RoleCode.TEACHER, order=1
    )

    admin = create_user_account(
        phone_number="+252615999201", first_name="Admin", last_name="User",
        password="ValidPassword123!", role_codes=[RoleCode.ADMIN], must_change_password=False, is_staff=True
    )
    ht = create_user_account(
        phone_number="+252615999202", first_name="Head", last_name="Teacher",
        password="ValidPassword123!", role_codes=[RoleCode.HEAD_TEACHER], must_change_password=False, is_staff=True
    )
    registrar = create_user_account(
        phone_number="+252615999203", first_name="Reg", last_name="Istrar",
        password="ValidPassword123!", role_codes=[RoleCode.REGISTRAR], must_change_password=False
    )
    accountant = create_user_account(
        phone_number="+252615999204", first_name="Acc", last_name="Ountant",
        password="ValidPassword123!", role_codes=[RoleCode.ACCOUNTANT], must_change_password=False
    )
    parent = create_user_account(
        phone_number="+252615999205", first_name="Par", last_name="Ent",
        password="ValidPassword123!", role_codes=[RoleCode.PARENT], must_change_password=False
    )

    # Teacher 1
    t1_user = create_user_account(
        phone_number="+252615999206", first_name="Ali", last_name="Teacher",
        password="ValidPassword123!", role_codes=[RoleCode.TEACHER], must_change_password=False
    )
    t1_staff, _ = create_staff_member({
        'first_name': 'Ali', 'last_name': 'Teacher', 'gender': 'MALE',
        'phone_number': '+252615999206', 'position': pos_teacher.id,
        'shifts': [shift_m.id], 'hire_date': '2026-01-01',
    }, actor=admin)
    t1_staff.user = t1_user
    t1_staff.save()

    # Teacher 2
    t2_user = create_user_account(
        phone_number="+252615999207", first_name="Hassan", last_name="Teacher",
        password="ValidPassword123!", role_codes=[RoleCode.TEACHER], must_change_password=False
    )
    t2_staff, _ = create_staff_member({
        'first_name': 'Hassan', 'last_name': 'Teacher', 'gender': 'MALE',
        'phone_number': '+252615999207', 'position': pos_teacher.id,
        'shifts': [shift_m.id], 'hire_date': '2026-01-01',
    }, actor=admin)
    t2_staff.user = t2_user
    t2_staff.save()

    # Assign Teacher 1 to Section 1-A for Math
    assign_subject_teacher(sec_1a, math, t1_staff, actor=admin)
    # Assign Teacher 2 to Section 1-B for English
    assign_subject_teacher(sec_1b, english, t2_staff, actor=admin)

    # Place a lesson for 1-A with Teacher 1
    place_entry(sec_1a, 0, p1, math, actor=admin)

    return {
        'year': year,
        'shift_m': shift_m,
        'grade1': grade1,
        'sec_1a': sec_1a,
        'sec_1b': sec_1b,
        'math': math,
        'english': english,
        'p1': p1,
        'p2': p2,
        'admin': admin,
        'ht': ht,
        'registrar': registrar,
        'accountant': accountant,
        'parent': parent,
        't1_user': t1_user,
        't1_staff': t1_staff,
        't2_user': t2_user,
        't2_staff': t2_staff,
    }


def test_timetable_permissions_matrix(client, db, timetable_ui_setup):
    env = timetable_ui_setup
    urls_to_test = [
        reverse('timetable:home'),
        reverse('timetable:teaching_days'),
        reverse('timetable:periods'),
        reverse('timetable:period_generator'),
        reverse('timetable:weekly_loads'),
        reverse('timetable:sections'),
        reverse('timetable:teacher_workload'),
        reverse('timetable:attention'),
    ]

    # 1. Admin allowed on all
    client.force_login(env['admin'])
    for u in urls_to_test:
        res = client.get(u)
        assert res.status_code == 200, f"Admin failed on {u}"

    # 2. Head Teacher allowed on all
    client.force_login(env['ht'])
    for u in urls_to_test:
        res = client.get(u)
        assert res.status_code == 200, f"Head Teacher failed on {u}"

    # 3. Denied roles: Registrar, Accountant, Parent get 403 and AuthEvent
    denied_users = [env['registrar'], env['accountant'], env['parent']]
    for user in denied_users:
        client.force_login(user)
        for u in urls_to_test:
            res = client.get(u)
            assert res.status_code == 403, f"User {user} was not denied on {u}"
            assert AuthEvent.objects.filter(
                user=user, event_type=AuthEvent.EVENT_PERMISSION_DENIED
            ).exists()

    # 4. Anonymous gets redirected to login
    client.logout()
    for u in urls_to_test:
        res = client.get(u)
        assert res.status_code == 302
        assert '/accounts/login/' in res['Location']


def test_section_timetable_scoping_and_idor(client, db, timetable_ui_setup):
    env = timetable_ui_setup

    # Admin can view Section 1-A and Section 1-B
    client.force_login(env['admin'])
    res = client.get(reverse('timetable:section_detail', kwargs={'pk': env['sec_1a'].id}))
    assert res.status_code == 200
    res = client.get(reverse('timetable:section_detail', kwargs={'pk': env['sec_1b'].id}))
    assert res.status_code == 200

    # Teacher 1 is assigned to Section 1-A -> can view 1-A
    client.force_login(env['t1_user'])
    res_1a = client.get(reverse('timetable:section_detail', kwargs={'pk': env['sec_1a'].id}))
    assert res_1a.status_code == 200

    # Teacher 1 is NOT assigned to Section 1-B -> gets 403 + AuthEvent
    res_1b = client.get(reverse('timetable:section_detail', kwargs={'pk': env['sec_1b'].id}))
    assert res_1b.status_code == 403
    assert AuthEvent.objects.filter(
        user=env['t1_user'], event_type=AuthEvent.EVENT_PERMISSION_DENIED
    ).exists()

    # Teacher 1 cannot place or clear entries in Section 1-A (editor actions require timetable.manage)
    res_place = client.post(
        reverse('timetable:section_place', kwargs={'pk': env['sec_1a'].id}),
        {'weekday': 1, 'period_id': str(env['p2'].id), 'subject_id': str(env['math'].id)}
    )
    assert res_place.status_code == 403

    res_clear = client.post(reverse('timetable:section_clear', kwargs={'pk': env['sec_1a'].id}))
    assert res_clear.status_code == 403


def test_teacher_timetable_idor(client, db, timetable_ui_setup):
    env = timetable_ui_setup

    # Teacher 1 viewing own timetable via my_timetable
    client.force_login(env['t1_user'])
    res_my = client.get(reverse('timetable:my_timetable'))
    assert res_my.status_code == 200
    assert env['t1_staff'].full_name.encode() in res_my.content

    # Teacher 1 viewing own timetable via teacher_detail
    res_own = client.get(reverse('timetable:teacher_detail', kwargs={'pk': env['t1_staff'].id}))
    assert res_own.status_code == 200

    # Teacher 1 viewing Teacher 2's timetable -> IDOR blocked (403 + AuthEvent)
    res_other = client.get(reverse('timetable:teacher_detail', kwargs={'pk': env['t2_staff'].id}))
    assert res_other.status_code == 403
    assert AuthEvent.objects.filter(
        user=env['t1_user'],
        event_type=AuthEvent.EVENT_PERMISSION_DENIED,
        details__action='teacher_timetable_idor_blocked'
    ).exists()

    # Admin and Head Teacher can view any teacher's timetable
    client.force_login(env['admin'])
    assert client.get(reverse('timetable:teacher_detail', kwargs={'pk': env['t1_staff'].id})).status_code == 200
    assert client.get(reverse('timetable:teacher_detail', kwargs={'pk': env['t2_staff'].id})).status_code == 200

    client.force_login(env['ht'])
    assert client.get(reverse('timetable:teacher_detail', kwargs={'pk': env['t1_staff'].id})).status_code == 200
    assert client.get(reverse('timetable:teacher_detail', kwargs={'pk': env['t2_staff'].id})).status_code == 200


def test_csrf_enforcement_on_post_endpoints(timetable_ui_setup):
    env = timetable_ui_setup
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(env['admin'])

    # POST without CSRF token must fail (403)
    res_place = csrf_client.post(
        reverse('timetable:section_place', kwargs={'pk': env['sec_1a'].id}),
        {'weekday': 1, 'period_id': str(env['p2'].id), 'subject_id': str(env['math'].id)}
    )
    assert res_place.status_code == 403

    res_clear = csrf_client.post(reverse('timetable:section_clear', kwargs={'pk': env['sec_1a'].id}))
    assert res_clear.status_code == 403


def test_csv_exports(client, db, timetable_ui_setup):
    env = timetable_ui_setup

    # 1. Section CSV Export
    client.force_login(env['admin'])
    res_sec = client.get(reverse('timetable:section_export_csv', kwargs={'pk': env['sec_1a'].id}))
    assert res_sec.status_code == 200
    assert res_sec['Content-Type'] == 'text/csv'
    assert res_sec['X-Content-Type-Options'] == 'nosniff'

    csv_content = res_sec.content.decode()
    # The math subject was named "=SUM(A1:A10)", formula injection sanitization should prepend "'"
    assert "'=SUM(A1:A10)" in csv_content
    assert env['t1_staff'].full_name in csv_content

    # Check AuditEvent
    assert AuditEvent.objects.filter(
        event_type="timetable.section_exported_csv",
        object_id=str(env['sec_1a'].id)
    ).exists()

    # 2. Teacher CSV Export
    res_tch = client.get(reverse('timetable:teacher_export_csv', kwargs={'pk': env['t1_staff'].id}))
    assert res_tch.status_code == 200
    assert res_tch['Content-Type'] == 'text/csv'
    assert res_tch['X-Content-Type-Options'] == 'nosniff'

    tch_csv_content = res_tch.content.decode()
    assert "'=SUM(A1:A10)" in tch_csv_content

    # Check AuditEvent
    assert AuditEvent.objects.filter(
        event_type="timetable.teacher_exported_csv",
        object_id=str(env['t1_staff'].id)
    ).exists()

    # 3. Denied roles cannot export
    client.force_login(env['registrar'])
    assert client.get(reverse('timetable:section_export_csv', kwargs={'pk': env['sec_1a'].id})).status_code == 403
    assert client.get(reverse('timetable:teacher_export_csv', kwargs={'pk': env['t1_staff'].id})).status_code == 403
