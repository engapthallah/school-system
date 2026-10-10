import pytest
import datetime
from django.utils import timezone
from django.urls import reverse
from apps.accounts.models import RoleCode, AuthEvent
from apps.accounts.services import create_user_account
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject, GradeLevelSubject
from apps.staff.models import (
    Position, StaffCategory, StaffMember, StaffStatus,
    ClassTeacherAssignment, SubjectTeacherAssignment
)
from apps.staff.services import create_staff_member, assign_class_teacher, assign_subject_teacher
from apps.students.models import Student, StudentStatus, Enrollment, EnrollmentStatus, Guardian, StudentGuardian
from apps.students.selectors import (
    students_visible_to, get_student_field_allowlist, get_guardian_field_allowlist
)


@pytest.fixture
def setup_scoping_env(db, create_roles):
    today = timezone.localdate()
    current_year = AcademicYear.objects.create(
        name=f"AY {today.year}",
        start_date=today.replace(month=1, day=1),
        end_date=today.replace(month=12, day=31),
        is_current=True
    )
    other_year = AcademicYear.objects.create(
        name=f"AY {today.year - 1}",
        start_date=today.replace(year=today.year - 1, month=1, day=1),
        end_date=today.replace(year=today.year - 1, month=12, day=31),
        is_current=False
    )
    shift_m, _ = Shift.objects.get_or_create(code="MORNING", defaults={'name': "Morning", 'order': 1})
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)

    sec_a = Section.objects.create(grade_level=grade, academic_year=current_year, name="1-A", shift=shift_m)
    sec_b = Section.objects.create(grade_level=grade, academic_year=current_year, name="1-B", shift=shift_m)
    sec_old = Section.objects.create(grade_level=grade, academic_year=other_year, name="1-Old", shift=shift_m)

    math = Subject.objects.create(name="Math", code="M1")
    GradeLevelSubject.objects.create(grade_level=grade, subject=math)

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    teacher_pos = Position.objects.create(
        title="Teacher Pos", category=cat_teach, default_role_code=RoleCode.TEACHER
    )

    admin_user = create_user_account(
        phone_number="+252615999010", first_name="Admin", last_name="Boss",
        password="ValidPassword123!", role_codes=[RoleCode.ADMIN], must_change_password=False, is_staff=True
    )

    # Students
    st_a1 = Student.objects.create(
        first_name="Student", last_name="A1", date_of_birth=datetime.date(2018, 1, 1),
        gender="MALE", status=StudentStatus.ACTIVE, medical_alerts="Peanut allergy"
    )
    Enrollment.objects.create(
        student=st_a1, section=sec_a, academic_year=current_year,
        status=EnrollmentStatus.ENROLLED, start_date=today
    )

    st_b1 = Student.objects.create(
        first_name="Student", last_name="B1", date_of_birth=datetime.date(2018, 2, 2),
        gender="FEMALE", status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=st_b1, section=sec_b, academic_year=current_year,
        status=EnrollmentStatus.ENROLLED, start_date=today
    )

    st_old = Student.objects.create(
        first_name="Student", last_name="Old", date_of_birth=datetime.date(2017, 3, 3),
        gender="MALE", status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=st_old, section=sec_old, academic_year=other_year,
        status=EnrollmentStatus.ENROLLED, start_date=today.replace(year=today.year - 1)
    )

    return {
        'current_year': current_year,
        'other_year': other_year,
        'shift_m': shift_m,
        'grade': grade,
        'sec_a': sec_a,
        'sec_b': sec_b,
        'sec_old': sec_old,
        'math': math,
        'teacher_pos': teacher_pos,
        'admin_user': admin_user,
        'st_a1': st_a1,
        'st_b1': st_b1,
        'st_old': st_old,
    }


def test_teacher_sees_only_assigned_sections_current_year(db, setup_scoping_env):
    env = setup_scoping_env

    # 1. Teacher with linked staff and class teacher assignment to Section 1-A
    teacher_user = create_user_account(
        phone_number="+252615999020", first_name="Teacher", last_name="One",
        password="ValidPassword123!", role_codes=[RoleCode.TEACHER], must_change_password=False
    )
    staff, _ = create_staff_member({
        'first_name': 'Teacher', 'last_name': 'One', 'gender': 'MALE',
        'phone_number': '+252615999020', 'position': env['teacher_pos'].id,
        'shifts': [env['shift_m'].id], 'hire_date': '2026-01-01',
    }, actor=env['admin_user'])
    staff.user = teacher_user
    staff.save()

    assign_class_teacher(env['sec_a'], staff, actor=env['admin_user'])

    visible = students_visible_to(teacher_user)
    assert visible.count() == 1
    assert visible.first() == env['st_a1']

    # 2. Subject-only teacher assigned to Section 1-B
    teacher2_user = create_user_account(
        phone_number="+252615999021", first_name="Teacher", last_name="Two",
        password="ValidPassword123!", role_codes=[RoleCode.TEACHER], must_change_password=False
    )
    staff2, _ = create_staff_member({
        'first_name': 'Teacher', 'last_name': 'Two', 'gender': 'FEMALE',
        'phone_number': '+252615999021', 'position': env['teacher_pos'].id,
        'shifts': [env['shift_m'].id], 'hire_date': '2026-01-01',
    }, actor=env['admin_user'])
    staff2.user = teacher2_user
    staff2.save()

    assign_subject_teacher(env['sec_b'], env['math'], staff2, actor=env['admin_user'])

    visible2 = students_visible_to(teacher2_user)
    assert visible2.count() == 1
    assert visible2.first() == env['st_b1']

    # 3. Teacher assigned ONLY to non-current academic year section sees NOBODY
    teacher3_user = create_user_account(
        phone_number="+252615999022", first_name="Teacher", last_name="Three",
        password="ValidPassword123!", role_codes=[RoleCode.TEACHER], must_change_password=False
    )
    staff3, _ = create_staff_member({
        'first_name': 'Teacher', 'last_name': 'Three', 'gender': 'MALE',
        'phone_number': '+252615999022', 'position': env['teacher_pos'].id,
        'shifts': [env['shift_m'].id], 'hire_date': '2025-01-01',
    }, actor=env['admin_user'])
    staff3.user = teacher33_user = teacher3_user
    staff3.save()
    assign_class_teacher(env['sec_old'], staff3, actor=env['admin_user'])

    assert students_visible_to(teacher3_user).count() == 0

    # 4. Teacher with no assignments sees NOBODY
    teacher_unassigned = create_user_account(
        phone_number="+252615999023", first_name="Teacher", last_name="None",
        password="ValidPassword123!", role_codes=[RoleCode.TEACHER], must_change_password=False
    )
    staff_unassigned, _ = create_staff_member({
        'first_name': 'Teacher', 'last_name': 'None', 'gender': 'MALE',
        'phone_number': '+252615999023', 'position': env['teacher_pos'].id,
        'shifts': [env['shift_m'].id], 'hire_date': '2026-01-01',
    }, actor=env['admin_user'])
    staff_unassigned.user = teacher_unassigned
    staff_unassigned.save()

    assert students_visible_to(teacher_unassigned).count() == 0

    # 5. Teacher with NO staff record sees NOBODY
    teacher_no_staff = create_user_account(
        phone_number="+252615999024", first_name="Ghost", last_name="Teacher",
        password="ValidPassword123!", role_codes=[RoleCode.TEACHER], must_change_password=False
    )
    assert students_visible_to(teacher_no_staff).count() == 0

    # 6. Teacher whose staff status is NOT active (e.g. SUSPENDED) sees NOBODY
    staff.status = StaffStatus.SUSPENDED
    staff.save()
    assert students_visible_to(teacher_user).count() == 0


def test_teacher_also_parent_union(db, setup_scoping_env):
    env = setup_scoping_env

    # User has both TEACHER and PARENT roles
    user = create_user_account(
        phone_number="+252615999025", first_name="Parent", last_name="Teacher",
        password="ValidPassword123!", role_codes=[RoleCode.TEACHER, RoleCode.PARENT], must_change_password=False
    )
    staff, _ = create_staff_member({
        'first_name': 'Parent', 'last_name': 'Teacher', 'gender': 'MALE',
        'phone_number': '+252615999025', 'position': env['teacher_pos'].id,
        'shifts': [env['shift_m'].id], 'hire_date': '2026-01-01',
    }, actor=env['admin_user'])
    staff.user = user
    staff.save()

    # Assigned to Section 1-A (contains st_a1)
    assign_class_teacher(env['sec_a'], staff, actor=env['admin_user'])

    # Guardian of st_b1 (in Section 1-B, which teacher does NOT teach)
    guardian = Guardian.objects.create(full_name="Parent Teacher", phone_number="+252615999025", user=user)
    StudentGuardian.objects.create(student=env['st_b1'], guardian=guardian, relationship="MOTHER", is_primary_contact=True)

    # Scoping UNION: sees both st_a1 (from teaching) and st_b1 (from parenting)
    visible = students_visible_to(user)
    assert visible.count() == 2
    visible_ids = set(visible.values_list('id', flat=True))
    assert env['st_a1'].id in visible_ids
    assert env['st_b1'].id in visible_ids


def test_teacher_field_allowlist_and_sensitive_exclusion(db, setup_scoping_env):
    env = setup_scoping_env

    teacher_user = create_user_account(
        phone_number="+252615999026", first_name="T", last_name="Allowlist",
        password="ValidPassword123!", role_codes=[RoleCode.TEACHER], must_change_password=False
    )

    s_fields = get_student_field_allowlist(teacher_user)
    assert 'has_medical_alert' in s_fields
    assert 'medical_alerts' not in s_fields
    assert 'notes' not in s_fields

    g_fields = get_guardian_field_allowlist(teacher_user)
    assert 'full_name' in g_fields
    assert 'phone_number' in g_fields
    assert 'relationship' in g_fields
    assert 'is_primary_contact' in g_fields
    assert 'is_emergency_contact' in g_fields
    assert 'national_id_number' not in g_fields

    # Verify has_medical_alert property on student
    assert env['st_a1'].has_medical_alert is True
    assert env['st_b1'].has_medical_alert is False


def test_idor_protection_for_teachers(client, db, setup_scoping_env):
    env = setup_scoping_env

    teacher_user = create_user_account(
        phone_number="+252615999027", first_name="Teacher", last_name="IDOR",
        password="ValidPassword123!", role_codes=[RoleCode.TEACHER], must_change_password=False
    )
    staff, _ = create_staff_member({
        'first_name': 'Teacher', 'last_name': 'IDOR', 'gender': 'MALE',
        'phone_number': '+252615999027', 'position': env['teacher_pos'].id,
        'shifts': [env['shift_m'].id], 'hire_date': '2026-01-01',
    }, actor=env['admin_user'])
    staff.user = teacher_user
    staff.save()

    # Teacher only assigned to Section 1-A
    assign_class_teacher(env['sec_a'], staff, actor=env['admin_user'])

    client.force_login(teacher_user)

    # 1. Can view Section 1-A roster
    resp_a = client.get(reverse('students:section_roster', kwargs={'pk': env['sec_a'].id}))
    assert resp_a.status_code == 200

    # 2. CANNOT view Section 1-B roster (IDOR attempt -> 403 and AuthEvent logged)
    resp_b = client.get(reverse('students:section_roster', kwargs={'pk': env['sec_b'].id}))
    assert resp_b.status_code == 403
    assert AuthEvent.objects.filter(
        user=teacher_user,
        event_type=AuthEvent.EVENT_PERMISSION_DENIED,
        details__action='section_roster_denied'
    ).exists()

    # 3. Can view student st_a1 profile
    resp_p_a = client.get(reverse('students:profile', kwargs={'pk': env['st_a1'].id}))
    assert resp_p_a.status_code == 200
    assert b"Medical Alert on File" in resp_p_a.content
    assert b"Peanut allergy" not in resp_p_a.content  # Medical text NOT shown

    # 4. CANNOT view student st_b1 profile (IDOR attempt -> 403/404 and AuthEvent logged)
    resp_p_b = client.get(reverse('students:profile', kwargs={'pk': env['st_b1'].id}))
    assert resp_p_b.status_code in [403, 404]
    assert AuthEvent.objects.filter(
        user=teacher_user,
        event_type=AuthEvent.EVENT_PERMISSION_DENIED,
        details__action='student_profile_denied'
    ).exists()

    # 5. Read-only: teacher cannot export CSV (403)
    resp_export = client.get(reverse('students:export_csv'))
    assert resp_export.status_code == 403

    # 6. Read-only: teacher cannot update student status (403)
    resp_status = client.post(reverse('students:update_status', kwargs={'pk': env['st_a1'].id}), {'new_status': 'SUSPENDED'})
    assert resp_status.status_code == 403

    # 7. Read-only: teacher cannot open admission wizard (403)
    resp_wiz = client.get(reverse('students:admission_wizard'))
    assert resp_wiz.status_code == 403
