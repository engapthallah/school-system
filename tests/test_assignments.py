import pytest
import datetime
import threading
from django.core.exceptions import ValidationError
from django.utils import timezone
from apps.accounts.models import RoleCode
from apps.accounts.services import create_user_account
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject, GradeLevelSubject
from apps.staff.models import (
    Position, StaffCategory, StaffMember, StaffStatus,
    ClassTeacherAssignment, SubjectTeacherAssignment
)
from apps.staff.services import (
    create_staff_member, assign_class_teacher, assign_subject_teacher,
    assign_class_teacher_to_all_subjects, end_assignment, preview_and_copy_assignments
)
from apps.staff.selectors import (
    get_teacher_workload, get_sections_without_class_teacher,
    get_section_subjects_without_teacher, get_teacher_classes
)
from apps.academics.services import can_archive_entity


@pytest.fixture
def admin_user(db, create_roles):
    return create_user_account(
        phone_number="+252615999001",
        first_name="Admin",
        last_name="User",
        password="ValidPassword123!",
        role_codes=[RoleCode.ADMIN],
        must_change_password=False,
        is_staff=True
    )


@pytest.fixture
def shifts(db):
    morning, _ = Shift.objects.get_or_create(code="MORNING", defaults={'name': "Morning", 'order': 1})
    afternoon, _ = Shift.objects.get_or_create(code="AFTERNOON", defaults={'name': "Afternoon", 'order': 2})
    return morning, afternoon


@pytest.fixture
def academic_year(db):
    today = timezone.localdate()
    return AcademicYear.objects.create(
        name=f"AY {today.year}",
        start_date=today.replace(month=1, day=1),
        end_date=today.replace(month=12, day=31),
        is_current=True
    )


@pytest.fixture
def setup_academic_data(db, academic_year, shifts):
    morning, afternoon = shifts
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    sec_morning = Section.objects.create(
        grade_level=grade,
        academic_year=academic_year,
        name="1-A",
        shift=morning
    )
    sec_afternoon = Section.objects.create(
        grade_level=grade,
        academic_year=academic_year,
        name="1-B",
        shift=afternoon
    )
    math = Subject.objects.create(name="Mathematics", code="MATH1")
    english = Subject.objects.create(name="English", code="ENG1")
    GradeLevelSubject.objects.create(grade_level=grade, subject=math)
    GradeLevelSubject.objects.create(grade_level=grade, subject=english)

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    cat_supp, _ = StaffCategory.objects.get_or_create(code='SUPPORT', defaults={'name': 'Support'})
    teacher_pos, _ = Position.objects.get_or_create(
        title="Teacher",
        defaults={'category': cat_teach, 'default_role_code': RoleCode.TEACHER, 'order': 3}
    )
    support_pos, _ = Position.objects.get_or_create(
        title="Cleaner",
        defaults={'category': cat_supp, 'order': 8}
    )

    return {
        'grade': grade,
        'sec_morning': sec_morning,
        'sec_afternoon': sec_afternoon,
        'math': math,
        'english': english,
        'teacher_pos': teacher_pos,
        'support_pos': support_pos,
        'morning': morning,
        'afternoon': afternoon,
    }


def make_staff(actor, **kwargs):
    defaults = {
        'first_name': 'Test',
        'last_name': 'Teacher',
        'gender': 'MALE',
        'phone_number': '+252615000000',
        'hire_date': '2026-01-01',
    }
    defaults.update(kwargs)
    staff, _ = create_staff_member(defaults, actor=actor)
    return staff


def test_assign_class_teacher_rules(db, admin_user, setup_academic_data):
    data = setup_academic_data
    teacher1 = make_staff(
        admin_user,
        first_name='Ali',
        last_name='Hassan',
        phone_number='+252615111222',
        position=data['teacher_pos'].id,
        shifts=[data['morning'].id, data['afternoon'].id],
    )

    cleaner = make_staff(
        admin_user,
        first_name='Farah',
        last_name='Warsame',
        phone_number='+252615111223',
        position=data['support_pos'].id,
        shifts=[data['morning'].id],
    )

    # 1. Cleaner (non-teaching) cannot be class teacher
    with pytest.raises(ValidationError, match="not in a TEACHING position"):
        assign_class_teacher(data['sec_morning'], cleaner, actor=admin_user)

    # 2. Shift match: teacher working only afternoon cannot take morning section
    teacher_afternoon_only = make_staff(
        admin_user,
        first_name='Amina',
        last_name='Noor',
        phone_number='+252615111224',
        position=data['teacher_pos'].id,
        shifts=[data['afternoon'].id],
    )

    with pytest.raises(ValidationError, match="does not work the Morning shift"):
        assign_class_teacher(data['sec_morning'], teacher_afternoon_only, actor=admin_user)

    # 3. Valid assignment
    cta = assign_class_teacher(data['sec_morning'], teacher1, actor=admin_user)
    assert cta.is_active is True
    assert cta.staff == teacher1

    # 4. Same teacher can be class teacher of ONE afternoon section too
    cta_pm = assign_class_teacher(data['sec_afternoon'], teacher1, actor=admin_user)
    assert cta_pm.is_active is True

    # 5. Teacher CANNOT be class teacher of a SECOND section in the same morning shift
    sec_morning_2 = Section.objects.create(
        grade_level=data['grade'],
        academic_year=data['sec_morning'].academic_year,
        name="1-C",
        shift=data['morning']
    )
    with pytest.raises(ValidationError, match="is already active class teacher of"):
        assign_class_teacher(sec_morning_2, teacher1, actor=admin_user)

    # 6. Replacement of class teacher in section 1-A
    teacher2 = make_staff(
        admin_user,
        first_name='Khadija',
        last_name='Ahmed',
        phone_number='+252615111225',
        position=data['teacher_pos'].id,
        shifts=[data['morning'].id],
    )

    new_cta = assign_class_teacher(data['sec_morning'], teacher2, actor=admin_user)
    cta.refresh_from_db()
    assert cta.is_active is False
    assert cta.end_date is not None
    assert new_cta.is_active is True
    assert new_cta.staff == teacher2


def test_assign_subject_teacher_rules(db, admin_user, setup_academic_data):
    data = setup_academic_data
    teacher = make_staff(
        admin_user,
        first_name='Mohamed',
        last_name='Osman',
        phone_number='+252615111226',
        position=data['teacher_pos'].id,
        shifts=[data['morning'].id],
    )

    # Subject not in grade level
    unrelated_subject = Subject.objects.create(name="Physics", code="PHY1")
    with pytest.raises(ValidationError, match="is not taught in"):
        assign_subject_teacher(data['sec_morning'], unrelated_subject, teacher, actor=admin_user)

    # Valid subject assignment
    sta = assign_subject_teacher(data['sec_morning'], data['math'], teacher, actor=admin_user)
    assert sta.is_active is True
    assert sta.subject == data['math']
    assert sta.staff == teacher

    # Replacement
    teacher2 = make_staff(
        admin_user,
        first_name='Sahra',
        last_name='Ali',
        phone_number='+252615111227',
        position=data['teacher_pos'].id,
        shifts=[data['morning'].id],
    )
    new_sta = assign_subject_teacher(data['sec_morning'], data['math'], teacher2, actor=admin_user)
    sta.refresh_from_db()
    assert sta.is_active is False
    assert new_sta.is_active is True
    assert new_sta.staff == teacher2


def test_assign_class_teacher_to_all_subjects(db, admin_user, setup_academic_data):
    data = setup_academic_data
    teacher = make_staff(
        admin_user,
        first_name='Jama',
        last_name='Aden',
        phone_number='+252615111228',
        position=data['teacher_pos'].id,
        shifts=[data['morning'].id],
    )

    # Assign as class teacher
    assign_class_teacher(data['sec_morning'], teacher, actor=admin_user)

    # Already has teacher for Math
    math_teacher = make_staff(
        admin_user,
        first_name='Hodan',
        last_name='Yusuf',
        phone_number='+252615111229',
        position=data['teacher_pos'].id,
        shifts=[data['morning'].id],
    )
    assign_subject_teacher(data['sec_morning'], data['math'], math_teacher, actor=admin_user)

    # Bulk assign
    result = assign_class_teacher_to_all_subjects(data['sec_morning'], actor=admin_user)
    assert len(result['created']) == 1  # English created
    assert result['created'][0]['subject'] == 'English'
    assert len(result['skipped']) == 1  # Math skipped
    assert result['skipped'][0]['subject'] == 'Mathematics'

    assert SubjectTeacherAssignment.objects.filter(
        section=data['sec_morning'], subject=data['english'], staff=teacher, is_active=True
    ).exists()


def test_end_assignment(db, admin_user, setup_academic_data):
    data = setup_academic_data
    teacher = make_staff(
        admin_user,
        first_name='Warsame',
        last_name='Abdi',
        phone_number='+252615111230',
        position=data['teacher_pos'].id,
        shifts=[data['morning'].id],
    )

    cta = assign_class_teacher(data['sec_morning'], teacher, actor=admin_user)
    ended = end_assignment(cta, actor=admin_user, reason="Teacher requested reassignment")
    assert ended.is_active is False
    assert ended.end_date == timezone.localdate()


def test_preview_and_copy_assignments(db, admin_user, setup_academic_data, academic_year, shifts):
    data = setup_academic_data
    morning, afternoon = shifts

    teacher = make_staff(
        admin_user,
        first_name='Bilan',
        last_name='Dirie',
        phone_number='+252615111231',
        position=data['teacher_pos'].id,
        shifts=[morning.id],
    )

    assign_class_teacher(data['sec_morning'], teacher, actor=admin_user)
    assign_subject_teacher(data['sec_morning'], data['math'], teacher, actor=admin_user)

    # Create target academic year
    target_year = AcademicYear.objects.create(
        name="AY 2027",
        start_date=datetime.date(2027, 1, 1),
        end_date=datetime.date(2027, 12, 31)
    )
    # Target section matching (grade_level, name, shift)
    target_sec = Section.objects.create(
        grade_level=data['grade'],
        academic_year=target_year,
        name="1-A",
        shift=morning
    )

    # Preview
    preview = preview_and_copy_assignments(academic_year.id, target_year.id, actor=admin_user, confirm=False)
    assert len(preview['class_teacher_proposals']) == 1
    assert preview['class_teacher_proposals'][0]['staff_id'] == teacher.id
    assert len(preview['subject_teacher_proposals']) == 1
    assert preview['subject_teacher_proposals'][0]['staff_id'] == teacher.id

    # Confirm
    confirmed = preview_and_copy_assignments(academic_year.id, target_year.id, actor=admin_user, confirm=True)
    assert confirmed['class_teacher_count'] == 1
    assert confirmed['subject_teacher_count'] == 1

    assert ClassTeacherAssignment.objects.filter(section=target_sec, staff=teacher, is_active=True).exists()
    assert SubjectTeacherAssignment.objects.filter(section=target_sec, subject=data['math'], staff=teacher, is_active=True).exists()


def test_archive_blockers_for_assignments(db, admin_user, setup_academic_data, academic_year):
    data = setup_academic_data
    teacher = make_staff(
        admin_user,
        first_name='Mustaf',
        last_name='Hashi',
        phone_number='+252615111232',
        position=data['teacher_pos'].id,
        shifts=[data['morning'].id],
    )

    assign_class_teacher(data['sec_morning'], teacher, actor=admin_user)
    assign_subject_teacher(data['sec_morning'], data['math'], teacher, actor=admin_user)

    # 1. AcademicYear blocked
    can_archive, reason = can_archive_entity('academic_year', academic_year)
    assert can_archive is False
    assert "active class teacher" in reason or "active" in reason

    # 2. Section blocked
    can_archive, reason = can_archive_entity('section', data['sec_morning'])
    assert can_archive is False
    assert "active class teacher" in reason

    # 3. Subject blocked
    can_archive, reason = can_archive_entity('subject', data['math'])
    assert can_archive is False
    assert "active teacher assignments" in reason

    # 4. Shift blocked
    can_archive, reason = can_archive_entity('shift', data['morning'])
    assert can_archive is False

    # 5. Position blocked (held by non-LEFT staff member)
    can_archive, reason = can_archive_entity('position', data['teacher_pos'])
    assert can_archive is False


def test_selectors_workload_and_missing(db, admin_user, setup_academic_data, academic_year):
    data = setup_academic_data
    teacher = make_staff(
        admin_user,
        first_name='Shukri',
        last_name='Gedi',
        phone_number='+252615111233',
        position=data['teacher_pos'].id,
        shifts=[data['morning'].id],
    )

    # Before assignment
    missing_ct = get_sections_without_class_teacher(academic_year)
    assert data['sec_morning'] in missing_ct
    assert data['sec_afternoon'] in missing_ct

    missing_st = get_section_subjects_without_teacher(academic_year)
    # Grade 1 has 2 subjects (Math, English) across 2 sections => 4 missing pairs
    assert len(missing_st) == 4

    # Assign class and subject teacher
    assign_class_teacher(data['sec_morning'], teacher, actor=admin_user)
    assign_subject_teacher(data['sec_morning'], data['math'], teacher, actor=admin_user)

    # After assignment
    missing_ct = get_sections_without_class_teacher(academic_year)
    assert data['sec_morning'] not in missing_ct
    assert data['sec_afternoon'] in missing_ct

    workload = get_teacher_workload(academic_year)
    t_workload = next(w for w in workload if w['staff'].id == teacher.id)
    assert t_workload['class_teacher_count'] == 1
    assert t_workload['subject_teacher_count'] == 1
    assert t_workload['total_assignments'] == 2


@pytest.mark.django_db(transaction=True)
def test_atomic_concurrent_class_teacher_assignment(admin_user, setup_academic_data):
    """Concurrent assignment of the same section by two threads results in exactly 1 active class teacher."""
    data = setup_academic_data
    teacher1 = make_staff(
        admin_user,
        first_name='Thread1',
        last_name='Teacher',
        phone_number='+252615111234',
        position=data['teacher_pos'].id,
        shifts=[data['morning'].id],
    )

    teacher2 = make_staff(
        admin_user,
        first_name='Thread2',
        last_name='Teacher',
        phone_number='+252615111235',
        position=data['teacher_pos'].id,
        shifts=[data['morning'].id],
    )

    def worker(teacher):
        from django.db import connection
        try:
            assign_class_teacher(data['sec_morning'], teacher, actor=admin_user)
        except Exception:
            pass
        finally:
            connection.close()

    t1 = threading.Thread(target=worker, args=(teacher1,))
    t2 = threading.Thread(target=worker, args=(teacher2,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    active_ctas = ClassTeacherAssignment.objects.filter(section=data['sec_morning'], is_active=True)
    assert active_ctas.count() == 1
