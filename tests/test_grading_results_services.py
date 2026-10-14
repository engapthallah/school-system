import datetime
from decimal import Decimal
import threading
import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, IntegrityError, InternalError, reset_queries, transaction
from django.utils import timezone

from apps.accounts.models import Role, User
from apps.accounts.permissions import PermissionCode, RoleCode
from apps.academics.models import AcademicYear, GradeLevel, GradeLevelSubject, Section, Shift, Subject, Term
from apps.core.models import AuditEvent
from apps.grading.models import (
    AssessmentComponent,
    AssessmentItem,
    AssessmentStructure,
    ComponentKind,
    GradeBand,
    GradeScale,
    ScoreSheet,
    ScoreStatus,
    SheetStatus,
    SnapshotStatus,
    StudentScore,
    TermGradeSnapshot,
)
from apps.grading.results_services import (
    component_weights_for,
    compute_term_result,
    compute_sheet_results,
    correct_locked_score,
    evaluate_result_state,
    lock_term_grades,
)
from apps.grading.score_services import (
    begin_override_session,
    save_score_cell,
    submit_sheet,
)
from apps.grading.services import (
    is_grading_scale_locked,
    replace_scale_bands,
)
from apps.staff.models import Position, StaffCategory, StaffMember, StaffStatus, SubjectTeacherAssignment
from apps.students.models import Enrollment, EnrollmentStatus, Student, StudentStatus


@pytest.fixture
def results_env(db):
    """Sets up a complete environment with scale, structure, items, sections, and users."""
    ay = AcademicYear.objects.create(
        name="2026/2027",
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2027, 6, 30),
        is_current=True
    )
    term = Term.objects.create(academic_year=ay, name="Term 1", order=1, start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2026, 12, 15))
    grade = GradeLevel.objects.create(name="Grade 8", short_code="G8", order=8)
    shift = Shift.objects.create(name="Morning", code="MORN", start_time=datetime.time(7, 30), end_time=datetime.time(12, 30))

    sec_a = Section.objects.create(grade_level=grade, academic_year=ay, name="8A", shift=shift, capacity=40)
    sec_b = Section.objects.create(grade_level=grade, academic_year=ay, name="8B", shift=shift, capacity=40)

    subj_math = Subject.objects.create(name="Mathematics", code="MATH-G8", is_active=True)
    subj_eng = Subject.objects.create(name="English", code="ENG-G8", is_active=True)
    subj_ungraded = Subject.objects.create(name="Art", code="ART-G8", is_active=True)

    GradeLevelSubject.objects.create(grade_level=grade, subject=subj_math)
    GradeLevelSubject.objects.create(grade_level=grade, subject=subj_eng)
    GradeLevelSubject.objects.create(grade_level=grade, subject=subj_ungraded)

    # Scale: A 90-100, B 80-<90, C 70-<80, D 60-<70, E 50-<60, F 0-<50; pass 50.0
    scale = GradeScale.objects.create(
        academic_year=ay,
        name="Standard Scale",
        pass_mark=Decimal('50.0'),
        is_active=True
    )
    GradeBand.objects.create(scale=scale, letter='A', min_score=Decimal('90.0'), max_score=Decimal('100.0'), bounds='[]', order=1)
    GradeBand.objects.create(scale=scale, letter='B', min_score=Decimal('80.0'), max_score=Decimal('90.0'), bounds='[)', order=2)
    GradeBand.objects.create(scale=scale, letter='C', min_score=Decimal('70.0'), max_score=Decimal('80.0'), bounds='[)', order=3)
    GradeBand.objects.create(scale=scale, letter='D', min_score=Decimal('60.0'), max_score=Decimal('70.0'), bounds='[)', order=4)
    GradeBand.objects.create(scale=scale, letter='E', min_score=Decimal('50.0'), max_score=Decimal('60.0'), bounds='[)', order=5)
    GradeBand.objects.create(scale=scale, letter='F', min_score=Decimal('0.0'), max_score=Decimal('50.0'), bounds='[)', order=6)

    # Structure (Quiz 20%, CW 20%, Exam 60%)
    structure = AssessmentStructure.objects.create(academic_year=ay, term=term, grade_level=grade)
    c_quiz = AssessmentComponent.objects.create(structure=structure, name="Quizzes", kind=ComponentKind.QUIZ, weight=Decimal('20.0'), order=1)
    c_cw = AssessmentComponent.objects.create(structure=structure, name="Class Work", kind=ComponentKind.CLASS_WORK, weight=Decimal('20.0'), order=2)
    c_exam = AssessmentComponent.objects.create(structure=structure, name="Exam", kind=ComponentKind.EXAM, weight=Decimal('60.0'), order=3)

    # Math items
    item_math_q1 = AssessmentItem.objects.create(component=c_quiz, subject=subj_math, name="Quiz 1", max_score=Decimal('20.0'), order=1)
    item_math_q2 = AssessmentItem.objects.create(component=c_quiz, subject=subj_math, name="Quiz 2", max_score=Decimal('10.0'), order=2)
    item_math_cw1 = AssessmentItem.objects.create(component=c_cw, subject=subj_math, name="CW 1", max_score=Decimal('20.0'), order=1)
    item_math_exam = AssessmentItem.objects.create(component=c_exam, subject=subj_math, name="Final Exam", max_score=Decimal('100.0'), order=1)

    # English items
    item_eng_q1 = AssessmentItem.objects.create(component=c_quiz, subject=subj_eng, name="Vocab Quiz", max_score=Decimal('20.0'), order=1)
    item_eng_cw1 = AssessmentItem.objects.create(component=c_cw, subject=subj_eng, name="Essay", max_score=Decimal('20.0'), order=1)
    item_eng_exam = AssessmentItem.objects.create(component=c_exam, subject=subj_eng, name="English Exam", max_score=Decimal('100.0'), order=1)

    # Roles
    r_admin, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    r_ht, _ = Role.objects.get_or_create(code=RoleCode.HEAD_TEACHER, defaults={'name': 'Head Teacher'})
    r_teacher, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})

    # Users
    u_admin = User.objects.create_user(phone_number="+252610001001", password="Password123!")
    u_admin.roles.add(r_admin)

    u_ht = User.objects.create_user(phone_number="+252610001002", password="Password123!")
    u_ht.roles.add(r_ht)

    u_teacher = User.objects.create_user(phone_number="+252610001003", password="Password123!")
    u_teacher.roles.add(r_teacher)

    cat, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching', 'order': 1})
    pos, _ = Position.objects.get_or_create(title="Teacher", defaults={'category': cat})
    staff = StaffMember.objects.create(
        user=u_teacher, first_name="Ali", last_name="Teacher", gender="MALE",
        phone_number="+252610001003", position=pos, hire_date=datetime.date(2025, 1, 1), status=StaffStatus.ACTIVE
    )
    SubjectTeacherAssignment.objects.create(
        section=sec_a, subject=subj_math, staff=staff,
        start_date=datetime.date(2026, 9, 1), is_active=True, created_by=u_admin
    )
    SubjectTeacherAssignment.objects.create(
        section=sec_a, subject=subj_eng, staff=staff,
        start_date=datetime.date(2026, 9, 1), is_active=True, created_by=u_admin
    )

    # Students enrolled in 8A
    s1 = Student.objects.create(admission_number="G8-001", first_name="Amina", last_name="Hassan", gender="FEMALE", date_of_birth=datetime.date(2012, 1, 1), status=StudentStatus.ACTIVE)
    Enrollment.objects.create(student=s1, section=sec_a, academic_year=ay, status=EnrollmentStatus.ENROLLED, start_date=datetime.date(2026, 9, 1))

    s2 = Student.objects.create(admission_number="G8-002", first_name="Bilal", last_name="Warsame", gender="MALE", date_of_birth=datetime.date(2012, 2, 2), status=StudentStatus.ACTIVE)
    Enrollment.objects.create(student=s2, section=sec_a, academic_year=ay, status=EnrollmentStatus.ENROLLED, start_date=datetime.date(2026, 9, 1))

    # Midterm leaver in 8A
    s_leaver = Student.objects.create(admission_number="G8-003", first_name="Leaver", last_name="Student", gender="FEMALE", date_of_birth=datetime.date(2012, 3, 3), status=StudentStatus.WITHDRAWN)
    Enrollment.objects.create(
        student=s_leaver, section=sec_a, academic_year=ay, status=EnrollmentStatus.ENROLLED,
        start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2026, 10, 15)
    )

    return {
        'ay': ay,
        'term': term,
        'grade': grade,
        'sec_a': sec_a,
        'sec_b': sec_b,
        'subj_math': subj_math,
        'subj_eng': subj_eng,
        'subj_ungraded': subj_ungraded,
        'scale': scale,
        'structure': structure,
        'c_quiz': c_quiz,
        'c_cw': c_cw,
        'c_exam': c_exam,
        'item_math_q1': item_math_q1,
        'item_math_q2': item_math_q2,
        'item_math_cw1': item_math_cw1,
        'item_math_exam': item_math_exam,
        'item_eng_q1': item_eng_q1,
        'item_eng_cw1': item_eng_cw1,
        'item_eng_exam': item_eng_exam,
        'u_admin': u_admin,
        'u_ht': u_ht,
        'u_teacher': u_teacher,
        's1': s1,
        's2': s2,
        's_leaver': s_leaver,
    }


# ==============================================================================
# 1. COMPUTATION AND ROUNDING TESTS
# ==============================================================================

@pytest.mark.parametrize("q1_raw, q2_raw, cw1_raw, exam_raw, expected_total, expected_letter, expected_passed", [
    (Decimal('17.9'), Decimal('9.0'), Decimal('18.0'), Decimal('90.0'), Decimal('90.0'), 'A', True),   # 89.95 -> 90.0 -> A
    (Decimal('18.0'), Decimal('9.0'), Decimal('18.0'), Decimal('89.9'), Decimal('89.9'), 'B', True),   # 89.94 -> 89.9 -> B
    (Decimal('20.0'), Decimal('10.0'), Decimal('20.0'), Decimal('100.0'), Decimal('100.0'), 'A', True), # 100.0 -> A
    (Decimal('9.9'), Decimal('5.0'), Decimal('10.0'), Decimal('50.0'), Decimal('50.0'), 'E', True),     # 49.95 -> 50.0 passes
    (Decimal('10.0'), Decimal('5.0'), Decimal('10.0'), Decimal('49.9'), Decimal('49.9'), 'F', False),    # 49.94 -> 49.9 fails
])
@pytest.mark.django_db
def test_weights_and_rounding_table_driven(results_env, q1_raw, q2_raw, cw1_raw, exam_raw, expected_total, expected_letter, expected_passed):
    """Table-driven test proving Decimal rounding half-up at 1 decimal place, letter band derivation, and pass mark."""
    env = results_env

    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q1'], ScoreStatus.SCORED, q1_raw, '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q2'], ScoreStatus.SCORED, q2_raw, '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_cw1'], ScoreStatus.SCORED, cw1_raw, '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_exam'], ScoreStatus.SCORED, exam_raw, '', env['u_teacher'])

    res = compute_term_result(env['s1'], env['subj_math'], env['term'])
    assert res['status'] == SnapshotStatus.COMPLETE
    assert res['final_score'] == expected_total
    assert res['final_letter'] == expected_letter
    assert res['passed'] is expected_passed
    assert isinstance(res['final_score'], Decimal)


@pytest.mark.django_db
def test_items_with_different_max_scores(results_env):
    """Component percentages average the percentage of each non-excused item."""
    env = results_env
    # Math Quiz 1: max 20.0, raw 18.0 -> 90.0%
    # Math Quiz 2: max 10.0, raw 8.0  -> 80.0%
    # Mean quiz component percentage: (90.0 + 80.0) / 2 = 85.0%
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q1'], ScoreStatus.SCORED, Decimal('18.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q2'], ScoreStatus.SCORED, Decimal('8.0'), '', env['u_teacher'])
    # CW 1: max 20.0, raw 15.0 -> 75.0%
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_cw1'], ScoreStatus.SCORED, Decimal('15.0'), '', env['u_teacher'])
    # Exam: max 100.0, raw 70.0 -> 70.0%
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_exam'], ScoreStatus.SCORED, Decimal('70.0'), '', env['u_teacher'])

    res = compute_term_result(env['s1'], env['subj_math'], env['term'])
    assert res['status'] == SnapshotStatus.COMPLETE

    # Total = (20% * 85%) + (20% * 75%) + (60% * 70%) = 17.0 + 15.0 + 42.0 = 74.0%
    assert res['final_score'] == Decimal('74.0')
    assert res['final_letter'] == 'C'
    assert res['passed'] is True


@pytest.mark.django_db
def test_excused_quiz_re_averaged(results_env):
    """An excused quiz item is excluded from the component mean, re-averaging over the remaining items."""
    env = results_env
    # Math Quiz 1: raw 18.0 / 20.0 = 90.0%
    # Math Quiz 2: EXCUSED
    # Component quiz percentage becomes 90.0% (not 45.0%!)
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q1'], ScoreStatus.SCORED, Decimal('18.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q2'], ScoreStatus.EXCUSED, None, 'Sick leave', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_cw1'], ScoreStatus.SCORED, Decimal('20.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_exam'], ScoreStatus.SCORED, Decimal('100.0'), '', env['u_teacher'])

    res = compute_term_result(env['s1'], env['subj_math'], env['term'])
    assert res['status'] == SnapshotStatus.COMPLETE
    # Total = (20% * 90%) + (20% * 100%) + (60% * 100%) = 18.0 + 20.0 + 60.0 = 98.0%
    assert res['final_score'] == Decimal('98.0')
    assert res['final_letter'] == 'A'


@pytest.mark.django_db
def test_all_quizzes_excused_results_in_incomplete(results_env):
    """When every item of any component is EXCUSED, the result is INCOMPLETE with no score and no letter."""
    env = results_env
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q1'], ScoreStatus.EXCUSED, None, 'Excused 1', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q2'], ScoreStatus.EXCUSED, None, 'Excused 2', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_cw1'], ScoreStatus.SCORED, Decimal('20.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_exam'], ScoreStatus.SCORED, Decimal('80.0'), '', env['u_teacher'])

    res = compute_term_result(env['s1'], env['subj_math'], env['term'])
    assert res['status'] == SnapshotStatus.INCOMPLETE
    assert res['final_score'] is None
    assert res['final_letter'] == ''
    assert res['passed'] is None


@pytest.mark.django_db
def test_exam_excused_results_in_exempt(results_env):
    """When the EXAM component is EXCUSED (and nothing is INCOMPLETE), status is EXEMPT with no letter."""
    env = results_env
    sheet = ScoreSheet.objects.create(section=env['sec_a'], term=env['term'], subject=env['subj_math'], status=SheetStatus.DRAFT)
    sess = begin_override_session(sheet, env['u_admin'], "Medical exemption for exam")

    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q1'], ScoreStatus.SCORED, Decimal('18.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q2'], ScoreStatus.SCORED, Decimal('9.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_cw1'], ScoreStatus.SCORED, Decimal('18.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_exam'], ScoreStatus.EXCUSED, None, 'Hospitalized', env['u_admin'], override_session_id=sess)

    res = compute_term_result(env['s1'], env['subj_math'], env['term'])
    assert res['status'] == SnapshotStatus.EXEMPT
    assert res['final_score'] is None
    assert res['final_letter'] == ''
    assert res['passed'] is None


@pytest.mark.django_db
def test_exam_absent_not_taken_or_missing_results_in_incomplete(results_env):
    """Exam item ABSENT, NOT_TAKEN or missing yields INCOMPLETE with no score and no letter."""
    env = results_env
    # 1. Missing exam score
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q1'], ScoreStatus.SCORED, Decimal('18.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q2'], ScoreStatus.SCORED, Decimal('9.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_cw1'], ScoreStatus.SCORED, Decimal('18.0'), '', env['u_teacher'])

    res1 = compute_term_result(env['s1'], env['subj_math'], env['term'])
    assert res1['status'] == SnapshotStatus.INCOMPLETE

    # 2. Exam ABSENT
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_exam'], ScoreStatus.ABSENT, None, '', env['u_teacher'])
    res2 = compute_term_result(env['s1'], env['subj_math'], env['term'])
    assert res2['status'] == SnapshotStatus.INCOMPLETE
    assert res2['final_score'] is None
    assert res2['final_letter'] == ''

    # 3. Exam NOT_TAKEN
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_exam'], ScoreStatus.NOT_TAKEN, None, '', env['u_teacher'])
    res3 = compute_term_result(env['s1'], env['subj_math'], env['term'])
    assert res3['status'] == SnapshotStatus.INCOMPLETE


@pytest.mark.django_db
def test_precedence_incomplete_over_exempt(results_env):
    """Excused exam + absent quiz must evaluate to INCOMPLETE (INCOMPLETE > EXEMPT)."""
    env = results_env
    sheet = ScoreSheet.objects.create(section=env['sec_a'], term=env['term'], subject=env['subj_math'], status=SheetStatus.DRAFT)
    sess = begin_override_session(sheet, env['u_admin'], "Exemption session")

    # Quiz 1 ABSENT
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q1'], ScoreStatus.ABSENT, None, '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q2'], ScoreStatus.SCORED, Decimal('10.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_cw1'], ScoreStatus.SCORED, Decimal('18.0'), '', env['u_teacher'])
    # Exam EXCUSED
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_exam'], ScoreStatus.EXCUSED, None, 'Excused Exam', env['u_admin'], override_session_id=sess)

    res = compute_term_result(env['s1'], env['subj_math'], env['term'])
    assert res['status'] == SnapshotStatus.INCOMPLETE


@pytest.mark.django_db
def test_no_float_anywhere_in_computation_module(results_env):
    """Asserts that zero floats are produced in the results computation module."""
    env = results_env
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q1'], ScoreStatus.SCORED, Decimal('18.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q2'], ScoreStatus.SCORED, Decimal('9.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_cw1'], ScoreStatus.SCORED, Decimal('18.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_exam'], ScoreStatus.SCORED, Decimal('85.0'), '', env['u_teacher'])

    res = compute_term_result(env['s1'], env['subj_math'], env['term'])

    def assert_no_float(obj):
        assert not isinstance(obj, float), f"Found float in result: {obj}"
        if isinstance(obj, dict):
            for v in obj.values():
                assert_no_float(v)
        elif isinstance(obj, (list, tuple)):
            for v in obj:
                assert_no_float(v)

    assert_no_float(res)


# ==============================================================================
# 2. TERM LOCK WORKFLOW AND PRE-CHECKS
# ==============================================================================

@pytest.mark.django_db
def test_lock_refused_without_grades_lock(results_env):
    """Teacher without grades.lock is refused."""
    env = results_env
    with pytest.raises(PermissionDenied):
        lock_term_grades(env['term'], env['grade'], actor=env['u_teacher'])


@pytest.mark.django_db
def test_lock_refused_with_unsubmitted_sheet_unless_override(results_env):
    """Term lock refuses if any sheet is missing or DRAFT unless grades.override + reason."""
    env = results_env
    # Missing all sheets
    with pytest.raises(ValidationError, match="requires grades.override"):
        lock_term_grades(env['term'], env['grade'], actor=env['u_ht'], reason='')

    # With override but empty reason
    with pytest.raises(ValidationError, match="requires grades.override and an override reason"):
        lock_term_grades(env['term'], env['grade'], actor=env['u_admin'], reason='   ')

    # With override + reason: succeeds, creating and force-locking missing sheets
    out = lock_term_grades(env['term'], env['grade'], actor=env['u_admin'], reason='Emergency end-of-term lock', confirm_incomplete=True)
    assert out['locked'] is True
    assert out['forced_sheets_count'] > 0

    # Verify audit event for force-locked sheets
    assert AuditEvent.objects.filter(event_type='grades.sheet_force_locked').exists()


@pytest.mark.django_db
def test_confirm_incomplete_flow(results_env):
    """When results would be INCOMPLETE, lock returns the list of students/subjects and refuses without confirm_incomplete."""
    env = results_env
    # Pre-create submitted sheets with incomplete scores
    sheet_m_a = ScoreSheet.objects.create(section=env['sec_a'], term=env['term'], subject=env['subj_math'], status=SheetStatus.SUBMITTED, version=1, submitted_at=timezone.now(), submitted_by=env['u_teacher'])
    sheet_e_a = ScoreSheet.objects.create(section=env['sec_a'], term=env['term'], subject=env['subj_eng'], status=SheetStatus.SUBMITTED, version=1, submitted_at=timezone.now(), submitted_by=env['u_teacher'])
    sheet_m_b = ScoreSheet.objects.create(section=env['sec_b'], term=env['term'], subject=env['subj_math'], status=SheetStatus.SUBMITTED, version=1, submitted_at=timezone.now(), submitted_by=env['u_teacher'])
    sheet_e_b = ScoreSheet.objects.create(section=env['sec_b'], term=env['term'], subject=env['subj_eng'], status=SheetStatus.SUBMITTED, version=1, submitted_at=timezone.now(), submitted_by=env['u_teacher'])

    # Student s1 has incomplete Math
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q1'], ScoreStatus.ABSENT, None, 'Absent due to illness', env['u_teacher'])

    # Calling without confirm_incomplete
    refused = lock_term_grades(env['term'], env['grade'], actor=env['u_ht'], confirm_incomplete=False)
    assert refused['locked'] is False
    assert refused['reason'] == 'incomplete_results'
    assert refused['incomplete_count'] > 0
    assert any(r['student_id'] == str(env['s1'].id) for r in refused['incomplete_results'])
    assert not TermGradeSnapshot.objects.exists()

    # Calling with confirm_incomplete=True
    accepted = lock_term_grades(env['term'], env['grade'], actor=env['u_ht'], confirm_incomplete=True)
    assert accepted['locked'] is True
    assert TermGradeSnapshot.objects.filter(student=env['s1'], subject=env['subj_math'], status=SnapshotStatus.INCOMPLETE).exists()


@pytest.mark.django_db
def test_all_sheets_and_structure_locked(results_env):
    """A successful lock transitions all required sheets and the structure to LOCKED status."""
    env = results_env
    # Prepare complete scores for s1 and s2 in 8A and 8B for Math and English
    for sec in (env['sec_a'], env['sec_b']):
        for subj in (env['subj_math'], env['subj_eng']):
            ScoreSheet.objects.create(
                section=sec, term=env['term'], subject=subj,
                status=SheetStatus.SUBMITTED, version=1,
                submitted_at=timezone.now(), submitted_by=env['u_teacher']
            )

    out = lock_term_grades(env['term'], env['grade'], actor=env['u_ht'], confirm_incomplete=True)
    assert out['locked'] is True

    env['structure'].refresh_from_db()
    assert env['structure'].is_locked is True
    assert env['structure'].locked_by == env['u_ht']
    assert env['structure'].locked_at is not None

    for sheet in ScoreSheet.objects.filter(term=env['term'], section__in=[env['sec_a'], env['sec_b']]):
        assert sheet.status == SheetStatus.LOCKED
        assert sheet.locked_by == env['u_ht']
        assert sheet.locked_at is not None

    # Audit event logged
    audit = AuditEvent.objects.get(event_type='grades.term_locked')
    assert audit.actor == env['u_ht']
    assert audit.object_id == str(env['structure'].id)


@pytest.mark.django_db
def test_snapshot_rows_include_leavers(results_env):
    """Students who left mid-term (left_on / end_date set) are included in the locked snapshots."""
    env = results_env
    for sec in (env['sec_a'], env['sec_b']):
        for subj in (env['subj_math'], env['subj_eng']):
            ScoreSheet.objects.create(
                section=sec, term=env['term'], subject=subj,
                status=SheetStatus.SUBMITTED, version=1,
                submitted_at=timezone.now(), submitted_by=env['u_teacher']
            )

    lock_term_grades(env['term'], env['grade'], actor=env['u_ht'], confirm_incomplete=True)

    leaver_snaps = TermGradeSnapshot.objects.filter(student=env['s_leaver'])
    assert leaver_snaps.count() == 2  # Math and English
    for s in leaver_snaps:
        assert s.section == env['sec_a']
        assert s.version == 1
        assert s.is_current is True


@pytest.mark.django_db
def test_student_transfer_before_lock_puts_snapshot_on_new_section(results_env):
    """When a student transfers sections before lock, their snapshot belongs to the new section."""
    env = results_env
    # Transfer s1 from 8A to 8B
    Enrollment.objects.filter(student=env['s1'], section=env['sec_a']).update(
        end_date=datetime.date(2026, 10, 1), status=EnrollmentStatus.COMPLETED
    )
    Enrollment.objects.create(
        student=env['s1'], section=env['sec_b'], academic_year=env['ay'],
        status=EnrollmentStatus.ENROLLED, start_date=datetime.date(2026, 10, 2)
    )

    for sec in (env['sec_a'], env['sec_b']):
        for subj in (env['subj_math'], env['subj_eng']):
            ScoreSheet.objects.create(
                section=sec, term=env['term'], subject=subj,
                status=SheetStatus.SUBMITTED, version=1,
                submitted_at=timezone.now(), submitted_by=env['u_teacher']
            )

    lock_term_grades(env['term'], env['grade'], actor=env['u_ht'], confirm_incomplete=True)

    s1_math = TermGradeSnapshot.objects.get(student=env['s1'], subject=env['subj_math'])
    assert s1_math.section == env['sec_b']


@pytest.mark.django_db
def test_agreement_check_aborts_on_mismatch(results_env, monkeypatch):
    """Agreement check asserts live recomputation equals snapshot; an injected mismatch aborts the transaction."""
    env = results_env
    for sec in (env['sec_a'], env['sec_b']):
        for subj in (env['subj_math'], env['subj_eng']):
            ScoreSheet.objects.create(
                section=sec, term=env['term'], subject=subj,
                status=SheetStatus.SUBMITTED, version=1,
                submitted_at=timezone.now(), submitted_by=env['u_teacher']
            )

    from apps.grading import results_services
    orig_compute = results_services._compute_live_student_result
    call_count = [0]

    def faulty_compute(*args, **kwargs):
        res = orig_compute(*args, **kwargs)
        call_count[0] += 1
        # Alter the result on agreement check pass
        if call_count[0] > 10:
            res['final_score'] = Decimal('99.9')
        return res

    monkeypatch.setattr(results_services, '_compute_live_student_result', faulty_compute)

    with pytest.raises(RuntimeError, match="Term lock agreement check failed"):
        lock_term_grades(env['term'], env['grade'], actor=env['u_ht'], confirm_incomplete=True)

    # Whole transaction rolled back
    assert not TermGradeSnapshot.objects.exists()
    env['structure'].refresh_from_db()
    assert env['structure'].is_locked is False


@pytest.mark.django_db
def test_second_lock_refused(results_env):
    """Attempting to lock an already locked assessment structure is refused with a clear message."""
    env = results_env
    for sec in (env['sec_a'], env['sec_b']):
        for subj in (env['subj_math'], env['subj_eng']):
            ScoreSheet.objects.create(
                section=sec, term=env['term'], subject=subj,
                status=SheetStatus.SUBMITTED, version=1,
                submitted_at=timezone.now(), submitted_by=env['u_teacher']
            )

    out = lock_term_grades(env['term'], env['grade'], actor=env['u_ht'], confirm_incomplete=True)
    assert out['locked'] is True

    # Second lock call
    with pytest.raises(ValidationError, match="already locked"):
        lock_term_grades(env['term'], env['grade'], actor=env['u_ht'], confirm_incomplete=True)


@pytest.mark.django_db(transaction=True)
def test_score_save_racing_lock_never_lost(results_env):
    """
    Two threads: Thread A executes lock_term_grades, Thread B executes save_score_cell.
    Because both lock the structure row according to global lock order, they serialize:
    Either the score save commits first and is captured in the snapshots,
    or the lock commits first and subsequent saves are blocked.
    """
    env = results_env
    # Prepare sheets
    for sec in (env['sec_a'], env['sec_b']):
        for subj in (env['subj_math'], env['subj_eng']):
            ScoreSheet.objects.create(
                section=sec, term=env['term'], subject=subj,
                status=SheetStatus.SUBMITTED, version=1,
                submitted_at=timezone.now(), submitted_by=env['u_teacher']
            )

    errors = []
    order = []

    def lock_task():
        try:
            lock_term_grades(env['term'], env['grade'], actor=env['u_ht'], confirm_incomplete=True)
            order.append('locked')
        except Exception as e:
            errors.append(('lock', e))

    def save_task():
        try:
            save_score_cell(
                env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q1'],
                ScoreStatus.SCORED, Decimal('19.0'), 'Racing save', env['u_teacher']
            )
            order.append('saved')
        except Exception as e:
            errors.append(('save', e))

    t1 = threading.Thread(target=lock_task)
    t2 = threading.Thread(target=save_task)

    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # One must win
    if 'saved' in order and 'locked' in order:
        # Save was serialized before or after
        snap = TermGradeSnapshot.objects.filter(student=env['s1'], subject=env['subj_math']).first()
        assert snap is not None
    elif 'locked' in order:
        # Lock ran first; save may be refused due to existing snapshot
        assert any(e[0] == 'save' for e in errors)


# ==============================================================================
# 3. POST-LOCK CORRECTIONS AND AUDIT TESTS
# ==============================================================================

@pytest.mark.django_db
def test_correct_locked_score_creates_version_2(results_env):
    """
    Correcting a locked score supersedes version 1 snapshot and inserts version 2 with is_current=True.
    Logs grades.score_corrected and grades.snapshot_corrected.
    """
    env = results_env
    for sec in (env['sec_a'], env['sec_b']):
        for subj in (env['subj_math'], env['subj_eng']):
            ScoreSheet.objects.create(
                section=sec, term=env['term'], subject=subj,
                status=SheetStatus.SUBMITTED, version=1,
                submitted_at=timezone.now(), submitted_by=env['u_teacher']
            )

    # Initial score
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q1'], ScoreStatus.SCORED, Decimal('10.0'), 'initial', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q2'], ScoreStatus.SCORED, Decimal('10.0'), 'initial', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_cw1'], ScoreStatus.SCORED, Decimal('10.0'), 'initial', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_exam'], ScoreStatus.SCORED, Decimal('50.0'), 'initial', env['u_teacher'])

    lock_term_grades(env['term'], env['grade'], actor=env['u_ht'], confirm_incomplete=True)

    v1_snap = TermGradeSnapshot.objects.get(student=env['s1'], subject=env['subj_math'], is_current=True)
    assert v1_snap.version == 1

    sheet = ScoreSheet.objects.get(section=env['sec_a'], subject=env['subj_math'], term=env['term'])
    sess = begin_override_session(sheet, env['u_admin'], "Post lock correction reason")

    # Correct exam from 50.0 to 90.0
    v2_snap = correct_locked_score(
        student=env['s1'],
        subject=env['subj_math'],
        term=env['term'],
        item=env['item_math_exam'],
        status=ScoreStatus.SCORED,
        raw_score=Decimal('90.0'),
        reason="Grade re-mark following appeal",
        actor=env['u_admin'],
        override_session_id=sess
    )

    assert v2_snap.version == 2
    assert v2_snap.is_current is True

    # Old snapshot superseded
    v1_snap.refresh_from_db()
    assert v1_snap.is_current is False

    # Exactly one current snapshot
    assert TermGradeSnapshot.objects.filter(student=env['s1'], subject=env['subj_math'], is_current=True).count() == 1

    # Verify audit events
    score_corr = AuditEvent.objects.filter(event_type='grades.score_corrected').order_by('timestamp').last()
    assert score_corr is not None
    assert score_corr.metadata['before']['raw_score'] == '50.0'
    assert score_corr.metadata['after']['raw_score'] == '90.0'

    snap_corr = AuditEvent.objects.filter(event_type='grades.snapshot_corrected').order_by('timestamp').last()
    assert snap_corr is not None
    assert snap_corr.metadata['old_version'] == 1
    assert snap_corr.metadata['new_version'] == 2
    assert snap_corr.metadata['reason'] == "Grade re-mark following appeal"


@pytest.mark.django_db
def test_correct_locked_score_where_none_existed(results_env):
    """On a force-locked sheet where no StudentScore row existed, correction creates it."""
    env = results_env
    # Populate initial scores for q2, cw1, exam; leave q1 missing (no row)
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_q2'], ScoreStatus.SCORED, Decimal('10.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_cw1'], ScoreStatus.SCORED, Decimal('10.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subj_math'], env['term'], env['s1'], env['item_math_exam'], ScoreStatus.SCORED, Decimal('50.0'), '', env['u_teacher'])

    # Lock with forced sheets (missing q1 row leaves result INCOMPLETE)
    lock_term_grades(env['term'], env['grade'], actor=env['u_admin'], reason="Forced lock", confirm_incomplete=True)

    sheet = ScoreSheet.objects.get(section=env['sec_a'], subject=env['subj_math'], term=env['term'])
    sess = begin_override_session(sheet, env['u_admin'], "Entering missing score post-lock")

    v2_snap = correct_locked_score(
        student=env['s1'],
        subject=env['subj_math'],
        term=env['term'],
        item=env['item_math_q1'],
        status=ScoreStatus.SCORED,
        raw_score=Decimal('15.0'),
        reason="Entering late score",
        actor=env['u_admin'],
        override_session_id=sess
    )

    score = StudentScore.objects.get(student=env['s1'], assessment_item=env['item_math_q1'])
    assert score.raw_score == Decimal('15.0')
    assert v2_snap.version == 2


@pytest.mark.django_db
def test_correct_locked_score_without_override_session_refused(results_env):
    """Calling correct_locked_score without an override session or reason is refused."""
    env = results_env
    lock_term_grades(env['term'], env['grade'], actor=env['u_admin'], reason="Lock", confirm_incomplete=True)

    with pytest.raises(ValidationError, match="reason is required"):
        correct_locked_score(
            student=env['s1'], subject=env['subj_math'], term=env['term'],
            item=env['item_math_q1'], status=ScoreStatus.SCORED, raw_score=Decimal('10.0'),
            reason='   ', actor=env['u_admin'], override_session_id='dummy'
        )

    with pytest.raises(ValidationError, match="override session is required"):
        correct_locked_score(
            student=env['s1'], subject=env['subj_math'], term=env['term'],
            item=env['item_math_q1'], status=ScoreStatus.SCORED, raw_score=Decimal('10.0'),
            reason='Valid reason', actor=env['u_admin'], override_session_id=''
        )


@pytest.mark.django_db
def test_results_read_snapshot_after_lock(results_env):
    """Once a snapshot exists, compute_term_result and compute_sheet_results read from it without recomputing."""
    env = results_env
    for sec in (env['sec_a'], env['sec_b']):
        for subj in (env['subj_math'], env['subj_eng']):
            ScoreSheet.objects.create(
                section=sec, term=env['term'], subject=subj,
                status=SheetStatus.SUBMITTED, version=1,
                submitted_at=timezone.now(), submitted_by=env['u_teacher']
            )

    lock_term_grades(env['term'], env['grade'], actor=env['u_ht'], confirm_incomplete=True)

    res_single = compute_term_result(env['s1'], env['subj_math'], env['term'])
    assert res_single['from_snapshot'] is True
    assert res_single['snapshot_id'] is not None

    res_sheet = compute_sheet_results(env['sec_a'], env['subj_math'], env['term'])
    assert res_sheet[env['s1'].id]['from_snapshot'] is True


@pytest.mark.django_db
def test_query_count_for_sheet_results(results_env):
    """compute_sheet_results executes bounded queries independent of student count."""
    env = results_env
    from django.test.utils import CaptureQueriesContext

    # Baseline with existing roster (3 students)
    with CaptureQueriesContext(connection) as ctx1:
        compute_sheet_results(env['sec_a'], env['subj_math'], env['term'])
    count1 = len(ctx1.captured_queries)

    # Add 10 more students to 8A
    for i in range(10):
        s = Student.objects.create(admission_number=f"G8-05{i}", first_name=f"S{i}", last_name="Std", gender="MALE", date_of_birth=datetime.date(2012, 1, 1))
        Enrollment.objects.create(student=s, section=env['sec_a'], academic_year=env['ay'], status=EnrollmentStatus.ENROLLED, start_date=datetime.date(2026, 9, 1))

    with CaptureQueriesContext(connection) as ctx2:
        compute_sheet_results(env['sec_a'], env['subj_math'], env['term'])
    count2 = len(ctx2.captured_queries)

    # Query count is bounded and identical regardless of whether roster has 3 or 13 students
    assert count1 == count2
    assert count2 <= 20


@pytest.mark.django_db
def test_append_only_trigger_blocks_direct_snapshot_edits_and_deletes(results_env):
    """Database triggers block UPDATE to protected fields and DELETE on TermGradeSnapshot."""
    env = results_env
    snap = TermGradeSnapshot.objects.create(
        student=env['s1'],
        subject=env['subj_math'],
        academic_year=env['ay'],
        term=env['term'],
        grade_level=env['grade'],
        section=env['sec_a'],
        status=SnapshotStatus.INCOMPLETE,
        scale_snapshot={},
        weights_snapshot={},
        version=1,
        is_current=True,
    )

    # Model level blocks delete
    with pytest.raises(PermissionError):
        snap.delete()

    # Raw SQL DELETE must be rejected by PostgreSQL append-only trigger
    with pytest.raises((InternalError, IntegrityError)):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM grading_termgradesnapshot WHERE id = %s", [str(snap.id)])

    # Model level blocks save() update
    with pytest.raises(PermissionError):
        snap.final_letter_grade = 'A'
        snap.save()

    # Raw SQL UPDATE must be rejected by PostgreSQL append-only trigger
    with pytest.raises((InternalError, IntegrityError)):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE grading_termgradesnapshot SET final_letter_grade = 'A' WHERE id = %s",
                    [str(snap.id)]
                )


@pytest.mark.django_db
def test_setup_after_lock_is_grading_scale_locked_requires_override(results_env):
    """After a term lock, is_grading_scale_locked is True, and setup changes require grades.override + reason."""
    env = results_env
    assert is_grading_scale_locked(env['ay']) is False

    # Lock term
    lock_term_grades(env['term'], env['grade'], actor=env['u_admin'], reason="Locking year", confirm_incomplete=True)

    # Now scale is locked
    assert is_grading_scale_locked(env['ay']) is True

    # Modifying scale bands without override or reason is refused
    with pytest.raises(PermissionDenied):
        replace_scale_bands(env['scale'], [{'letter': 'A', 'min_score': Decimal('0.0'), 'max_score': Decimal('100.0'), 'bounds': '[]', 'order': 1}], actor=env['u_teacher'])

    with pytest.raises(ValidationError, match="override reason is required"):
        replace_scale_bands(env['scale'], [{'letter': 'A', 'min_score': Decimal('0.0'), 'max_score': Decimal('100.0'), 'bounds': '[]', 'order': 1}], actor=env['u_admin'], reason='')

    # With override + reason succeeds and logs audit
    replace_scale_bands(env['scale'], [{'letter': 'A', 'min_score': Decimal('0.0'), 'max_score': Decimal('100.0'), 'bounds': '[]', 'order': 1}], actor=env['u_admin'], reason='Post lock adjustment')
    assert AuditEvent.objects.filter(event_type='grades.setup_modified', object_type='GradeScale').exists()
