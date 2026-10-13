import datetime
import threading
from decimal import Decimal
import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import ProtectedError

from apps.accounts.models import User
from apps.accounts.permissions import RoleCode, PermissionCode
from apps.academics.models import AcademicYear, Term, GradeLevel, Section, Subject, GradeLevelSubject
from apps.core.models import AuditEvent
from apps.grading.models import (
    GradeScale,
    GradeBand,
    AssessmentStructure,
    AssessmentComponent,
    AssessmentItem,
    ComponentKind,
    StudentScore,
    ScoreStatus,
    TermGradeSnapshot,
    SnapshotStatus,
)
from apps.grading.services import (
    round_percentage,
    map_score_to_band,
    replace_scale_bands,
    activate_scale,
    save_assessment_structure,
    save_assessment_items,
    structure_readiness,
    is_grading_scale_locked,
)
from apps.students.models import Student, StudentStatus


@pytest.fixture
def service_base_data(db, create_roles):
    """Base academic, user, and role setup for service layer tests."""
    year = AcademicYear.objects.create(
        name='2026-2027',
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2027, 6, 30),
        is_current=True
    )
    term = Term.objects.create(
        academic_year=year,
        name='Term 1',
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2026, 12, 15),
        order=1
    )
    grade = GradeLevel.objects.create(name='Grade 7', short_code='G7', order=7)
    section = Section.objects.create(
        grade_level=grade,
        academic_year=year,
        name='A',
        capacity=30
    )
    math = Subject.objects.create(name='Mathematics', code='MTH-7', is_active=True)
    english = Subject.objects.create(name='English', code='ENG-7', is_active=True)
    inactive_subj = Subject.objects.create(name='French', code='FR-7', is_active=False)

    GradeLevelSubject.objects.create(grade_level=grade, subject=math)
    GradeLevelSubject.objects.create(grade_level=grade, subject=english)
    GradeLevelSubject.objects.create(grade_level=grade, subject=inactive_subj)

    admin_user = User.objects.create_user(
        phone_number='+252615000001',
        password='Password123!',
        first_name='Admin',
        last_name='User'
    )
    admin_user.roles.add(create_roles[RoleCode.ADMIN])

    head_teacher = User.objects.create_user(
        phone_number='+252615000002',
        password='Password123!',
        first_name='Head',
        last_name='Teacher'
    )
    head_teacher.roles.add(create_roles[RoleCode.HEAD_TEACHER])

    teacher = User.objects.create_user(
        phone_number='+252615000003',
        password='Password123!',
        first_name='Class',
        last_name='Teacher'
    )
    teacher.roles.add(create_roles[RoleCode.TEACHER])

    student = Student.objects.create(
        admission_number='GRD-SVC-01',
        first_name='Hassan',
        last_name='Ali',
        date_of_birth=datetime.date(2013, 1, 1),
        gender='MALE',
        status=StudentStatus.ACTIVE
    )

    return {
        'year': year,
        'term': term,
        'grade': grade,
        'section': section,
        'math': math,
        'english': english,
        'inactive_subj': inactive_subj,
        'admin_user': admin_user,
        'head_teacher': head_teacher,
        'teacher': teacher,
        'student': student,
    }


@pytest.fixture
def standard_scale(service_base_data):
    """Fixture providing a GradeScale with standard pending bands."""
    year = service_base_data['year']
    scale = GradeScale.objects.create(
        academic_year=year,
        name='Standard Secondary Scale',
        pass_mark=Decimal('50.0'),
        is_active=True
    )
    GradeBand.objects.create(scale=scale, letter='F', min_score=Decimal('0.0'), max_score=Decimal('50.0'), bounds='[)', order=1)
    GradeBand.objects.create(scale=scale, letter='E', min_score=Decimal('50.0'), max_score=Decimal('60.0'), bounds='[)', order=2)
    GradeBand.objects.create(scale=scale, letter='D', min_score=Decimal('60.0'), max_score=Decimal('70.0'), bounds='[)', order=3)
    GradeBand.objects.create(scale=scale, letter='C', min_score=Decimal('70.0'), max_score=Decimal('80.0'), bounds='[)', order=4)
    GradeBand.objects.create(scale=scale, letter='B', min_score=Decimal('80.0'), max_score=Decimal('90.0'), bounds='[)', order=5)
    GradeBand.objects.create(scale=scale, letter='A', min_score=Decimal('90.0'), max_score=Decimal('100.0'), bounds='[]', order=6)
    return scale


# ==============================================================================
# 1. ROUNDING AND SCORE TO BAND MAPPING TESTS
# ==============================================================================

def test_round_percentage_validation():
    """Asserts round_percentage validates inputs and rounds half up to 1 decimal place."""
    assert round_percentage(Decimal('89.95')) == Decimal('90.0')
    assert round_percentage(Decimal('89.94')) == Decimal('89.9')
    assert round_percentage(100.0) == Decimal('100.0')
    assert round_percentage(0.0) == Decimal('0.0')
    assert round_percentage('55.55') == Decimal('55.6')

    # Rejection of invalid, NaN, infinite, None, or out-of-range values
    with pytest.raises(ValueError, match="cannot be None"):
        round_percentage(None)
    with pytest.raises(ValueError, match="Invalid numeric score"):
        round_percentage("invalid")
    with pytest.raises(ValueError, match="NaN or infinite"):
        round_percentage(Decimal('NaN'))
    with pytest.raises(ValueError, match="out of bounds"):
        round_percentage(Decimal('-0.1'))
    with pytest.raises(ValueError, match="out of bounds"):
        round_percentage(Decimal('100.1'))


def test_map_score_to_band_boundaries_and_rules(standard_scale):
    """
    Asserts map_score_to_band correctly classifies scores into bands,
    matching 100.0 to top band, 0.0 to lowest, and rounding 89.95->90.0->A, 89.94->89.9->B.
    """
    # 100.0 maps to A
    assert map_score_to_band(standard_scale, Decimal('100.0')).letter == 'A'
    # 0.0 maps to F
    assert map_score_to_band(standard_scale, Decimal('0.0')).letter == 'F'

    # Rounded score mapping
    r_high = round_percentage(Decimal('89.95'))  # 90.0
    assert r_high == Decimal('90.0')
    assert map_score_to_band(standard_scale, r_high).letter == 'A'

    r_low = round_percentage(Decimal('89.94'))  # 89.9
    assert r_low == Decimal('89.9')
    assert map_score_to_band(standard_scale, r_low).letter == 'B'

    # Boundary at pass mark 50.0
    assert map_score_to_band(standard_scale, Decimal('50.0')).letter == 'E'
    assert map_score_to_band(standard_scale, Decimal('49.9')).letter == 'F'

    # Out of range scores raise ValueError
    with pytest.raises(ValueError, match="outside valid score range"):
        map_score_to_band(standard_scale, Decimal('-1.0'))
    with pytest.raises(ValueError, match="outside valid score range"):
        map_score_to_band(standard_scale, Decimal('101.0'))


def test_map_score_to_band_raises_for_scale_with_gap(service_base_data):
    """Asserts map_score_to_band raises clear ValueError when scale has a gap."""
    scale = GradeScale.objects.create(
        academic_year=service_base_data['year'],
        name='Gap Scale',
        pass_mark=Decimal('50.0')
    )
    # Band F covers 0 to 50, Band A covers 80 to 100. Score 65.0 falls in gap [50, 80).
    GradeBand.objects.create(scale=scale, letter='F', min_score=Decimal('0.0'), max_score=Decimal('50.0'), bounds='[)', order=1)
    GradeBand.objects.create(scale=scale, letter='A', min_score=Decimal('80.0'), max_score=Decimal('100.0'), bounds='[]', order=2)

    with pytest.raises(ValueError, match="gap in scale configuration"):
        map_score_to_band(scale, Decimal('65.0'))


# ==============================================================================
# 2. REPLACE SCALE BANDS & CONCURRENCY TESTS
# ==============================================================================

@pytest.mark.django_db
def test_replace_scale_bands_validation_rules(service_base_data):
    """Asserts replace_scale_bands enforces all structural and boundary validation rules."""
    year = service_base_data['year']
    admin = service_base_data['admin_user']
    teacher = service_base_data['teacher']

    scale = GradeScale.objects.create(academic_year=year, name='Test Scale', pass_mark=Decimal('50.0'))

    # 1. Permission check: Teacher lacks grades.configure
    with pytest.raises(PermissionDenied):
        replace_scale_bands(scale, [], teacher)

    # 2. Empty bands list rejected
    with pytest.raises(ValidationError, match="At least one grade band is required"):
        replace_scale_bands(scale, [], admin)

    # 3. Lowest band not starting at 0.0 rejected
    with pytest.raises(ValidationError, match="lowest grade band must start at min_score 0.0"):
        replace_scale_bands(scale, [
            {'letter': 'A', 'min_score': Decimal('10.0'), 'max_score': Decimal('100.0'), 'bounds': '[]', 'order': 1}
        ], admin)

    # 4. Highest band not ending at 100.0 rejected
    with pytest.raises(ValidationError, match="highest grade band must end at max_score 100.0"):
        replace_scale_bands(scale, [
            {'letter': 'A', 'min_score': Decimal('0.0'), 'max_score': Decimal('99.0'), 'bounds': '[]', 'order': 1}
        ], admin)

    # 5. Highest band without bounds '[]' rejected
    with pytest.raises(ValidationError, match="highest grade band must have inclusive upper bounds '\\[\\]'"):
        replace_scale_bands(scale, [
            {'letter': 'A', 'min_score': Decimal('0.0'), 'max_score': Decimal('100.0'), 'bounds': '[)', 'order': 1}
        ], admin)

    # 6. Gap between bands rejected
    with pytest.raises(ValidationError, match="Gap or overlap detected"):
        replace_scale_bands(scale, [
            {'letter': 'F', 'min_score': Decimal('0.0'), 'max_score': Decimal('50.0'), 'bounds': '[)', 'order': 1},
            {'letter': 'A', 'min_score': Decimal('60.0'), 'max_score': Decimal('100.0'), 'bounds': '[]', 'order': 2},
        ], admin)

    # 7. Duplicate letters rejected
    with pytest.raises(ValidationError, match="letters must be unique"):
        replace_scale_bands(scale, [
            {'letter': 'A', 'min_score': Decimal('0.0'), 'max_score': Decimal('50.0'), 'bounds': '[)', 'order': 1},
            {'letter': 'A', 'min_score': Decimal('50.0'), 'max_score': Decimal('100.0'), 'bounds': '[]', 'order': 2},
        ], admin)

    # 8. Duplicate order rejected
    with pytest.raises(ValidationError, match="order values must be unique"):
        replace_scale_bands(scale, [
            {'letter': 'F', 'min_score': Decimal('0.0'), 'max_score': Decimal('50.0'), 'bounds': '[)', 'order': 1},
            {'letter': 'A', 'min_score': Decimal('50.0'), 'max_score': Decimal('100.0'), 'bounds': '[]', 'order': 1},
        ], admin)


@pytest.mark.django_db
def test_replace_scale_bands_atomic_replacement_and_audit(service_base_data):
    """Asserts successful atomic band replacement and AuditEvent recording."""
    year = service_base_data['year']
    admin = service_base_data['admin_user']
    scale = GradeScale.objects.create(academic_year=year, name='Replacement Scale', pass_mark=Decimal('50.0'))

    bands = [
        {'letter': 'FAIL', 'min_score': Decimal('0.0'), 'max_score': Decimal('50.0'), 'bounds': '[)', 'order': 1},
        {'letter': 'PASS', 'min_score': Decimal('50.0'), 'max_score': Decimal('100.0'), 'bounds': '[]', 'order': 2},
    ]

    replace_scale_bands(scale, bands, admin, reason="Initial configuration")

    assert scale.bands.count() == 2
    assert scale.bands.filter(letter='PASS').exists()

    # Check AuditEvent
    event = AuditEvent.objects.filter(event_type='grades.scale_saved').first()
    assert event is not None
    assert event.actor == admin
    assert event.metadata['reason'] == "Initial configuration"
    assert len(event.metadata['after']) == 2


@pytest.mark.django_db(transaction=True)
def test_replace_scale_bands_two_thread_concurrency(service_base_data):
    """
    Two-thread test: concurrent replace_scale_bands calls serialize via select_for_update.
    The second call waits and the final state is consistent.
    """
    year = service_base_data['year']
    admin = service_base_data['admin_user']
    scale = GradeScale.objects.create(academic_year=year, name='Concurrent Scale', pass_mark=Decimal('50.0'))

    bands_v1 = [
        {'letter': 'F', 'min_score': Decimal('0.0'), 'max_score': Decimal('60.0'), 'bounds': '[)', 'order': 1},
        {'letter': 'P', 'min_score': Decimal('60.0'), 'max_score': Decimal('100.0'), 'bounds': '[]', 'order': 2},
    ]
    bands_v2 = [
        {'letter': 'F', 'min_score': Decimal('0.0'), 'max_score': Decimal('40.0'), 'bounds': '[)', 'order': 1},
        {'letter': 'P', 'min_score': Decimal('40.0'), 'max_score': Decimal('100.0'), 'bounds': '[]', 'order': 2},
    ]

    errors = []

    def run_replace(band_set, tag):
        try:
            replace_scale_bands(scale, band_set, admin, reason=f"Thread {tag}")
        except Exception as e:
            errors.append(e)
        finally:
            connection.close()

    t1 = threading.Thread(target=run_replace, args=(bands_v1, "1"))
    t2 = threading.Thread(target=run_replace, args=(bands_v2, "2"))

    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(errors) == 0
    scale.refresh_from_db()
    # Final state is consistent (exactly 2 contiguous bands)
    assert scale.bands.count() == 2
    min_scores = sorted(list(scale.bands.values_list('min_score', flat=True)))
    assert min_scores[0] == Decimal('0.0')


# ==============================================================================
# 3. SCALE ACTIVATION & DEACTIVATION
# ==============================================================================

@pytest.mark.django_db
def test_activate_scale_deactivates_competing_scale(service_base_data):
    """Asserts activating a scale atomically deactivates other active scale for that year."""
    year = service_base_data['year']
    admin = service_base_data['admin_user']

    scale1 = GradeScale.objects.create(academic_year=year, name='Scale 1', pass_mark=Decimal('50.0'), is_active=True)
    scale2 = GradeScale.objects.create(academic_year=year, name='Scale 2', pass_mark=Decimal('50.0'), is_active=False)

    activate_scale(scale2, admin, reason="Activating Scale 2")

    scale1.refresh_from_db()
    scale2.refresh_from_db()
    assert scale1.is_active is False
    assert scale2.is_active is True

    # AuditEvent check
    event = AuditEvent.objects.filter(event_type='grades.scale_activated').first()
    assert event is not None
    assert event.actor == admin


# ==============================================================================
# 4. SETUP EDITABILITY & OVERRIDE RULES
# ==============================================================================

@pytest.mark.django_db
def test_scale_editability_locked_after_term_lock(service_base_data):
    """
    Asserts scale bands cannot be changed after term lock (is_locked=True or snapshot exists)
    without grades.override + non-empty reason.
    """
    year = service_base_data['year']
    term = service_base_data['term']
    grade = service_base_data['grade']
    admin = service_base_data['admin_user']
    head = service_base_data['head_teacher']
    teacher = service_base_data['teacher']

    scale = GradeScale.objects.create(academic_year=year, name='Lock Test Scale', pass_mark=Decimal('50.0'))
    bands = [
        {'letter': 'F', 'min_score': Decimal('0.0'), 'max_score': Decimal('50.0'), 'bounds': '[)', 'order': 1},
        {'letter': 'P', 'min_score': Decimal('50.0'), 'max_score': Decimal('100.0'), 'bounds': '[]', 'order': 2},
    ]
    replace_scale_bands(scale, bands, head)

    # Lock term via AssessmentStructure
    struct = AssessmentStructure.objects.create(
        academic_year=year,
        term=term,
        grade_level=grade,
        is_locked=True,
        locked_by=admin
    )
    assert is_grading_scale_locked(year) is True

    # Attempt edit without reason raises ValidationError
    with pytest.raises(ValidationError, match="override reason is required"):
        replace_scale_bands(scale, bands, head, reason="")

    # Teacher lacks grades.override permission -> PermissionDenied
    with pytest.raises(PermissionDenied):
        replace_scale_bands(scale, bands, teacher, reason="Teacher override")

    # Head teacher with grades.override and non-empty reason succeeds
    replace_scale_bands(scale, bands, head, reason="Emergency syllabus calibration approved by board")

    event = AuditEvent.objects.filter(event_type='grades.setup_modified').first()
    assert event is not None
    assert event.actor == head
    assert event.metadata['reason'] == "Emergency syllabus calibration approved by board"


# ==============================================================================
# 5. ASSESSMENT STRUCTURE SERVICE TESTS
# ==============================================================================

@pytest.mark.django_db
def test_save_assessment_structure_validation_and_permissions(service_base_data):
    """Asserts save_assessment_structure validates weights, kinds, and permissions."""
    term = service_base_data['term']
    grade = service_base_data['grade']
    head = service_base_data['head_teacher']
    teacher = service_base_data['teacher']

    # 1. Permission check
    with pytest.raises(PermissionDenied):
        save_assessment_structure(term, grade, [], teacher)

    # 2. Missing component kinds
    invalid_kinds = [
        {'kind': ComponentKind.QUIZ, 'weight': Decimal('50.00'), 'name': 'Quizzes'},
        {'kind': ComponentKind.EXAM, 'weight': Decimal('50.00'), 'name': 'Exams'},
    ]
    with pytest.raises(ValidationError, match="exactly QUIZ, CLASS_WORK, and EXAM"):
        save_assessment_structure(term, grade, invalid_kinds, head)

    # 3. Weights total != 100
    invalid_weights = [
        {'kind': ComponentKind.QUIZ, 'weight': Decimal('20.00'), 'name': 'Quizzes'},
        {'kind': ComponentKind.CLASS_WORK, 'weight': Decimal('20.00'), 'name': 'Class Work'},
        {'kind': ComponentKind.EXAM, 'weight': Decimal('50.00'), 'name': 'Exams'},  # Total 90
    ]
    with pytest.raises(ValidationError, match="must equal exactly 100%"):
        save_assessment_structure(term, grade, invalid_weights, head)

    # 4. Valid save
    valid_components = [
        {'kind': ComponentKind.QUIZ, 'weight': Decimal('20.00'), 'name': 'Quizzes', 'order': 1},
        {'kind': ComponentKind.CLASS_WORK, 'weight': Decimal('20.00'), 'name': 'Class Work', 'order': 2},
        {'kind': ComponentKind.EXAM, 'weight': Decimal('60.00'), 'name': 'Exams', 'order': 3},
    ]
    struct = save_assessment_structure(term, grade, valid_components, head)
    assert struct.components.count() == 3

    event = AuditEvent.objects.filter(event_type='grades.structure_saved').first()
    assert event is not None
    assert event.actor == head


@pytest.mark.django_db
def test_save_assessment_structure_blocked_once_scores_exist(service_base_data):
    """
    Asserts structure weights/components are blocked once StudentScore exists,
    requiring grades.override + reason + grades.setup_modified audit.
    """
    term = service_base_data['term']
    grade = service_base_data['grade']
    head = service_base_data['head_teacher']
    math = service_base_data['math']
    student = service_base_data['student']
    sec = service_base_data['section']

    components = [
        {'kind': ComponentKind.QUIZ, 'weight': Decimal('20.00'), 'name': 'Quizzes', 'order': 1},
        {'kind': ComponentKind.CLASS_WORK, 'weight': Decimal('20.00'), 'name': 'Class Work', 'order': 2},
        {'kind': ComponentKind.EXAM, 'weight': Decimal('60.00'), 'name': 'Exams', 'order': 3},
    ]
    struct = save_assessment_structure(term, grade, components, head)

    # Add item and student score
    comp_quiz = struct.components.get(kind=ComponentKind.QUIZ)
    item = AssessmentItem.objects.create(component=comp_quiz, subject=math, name='Quiz 1', max_score=Decimal('20.0'))
    StudentScore.objects.create(student=student, assessment_item=item, entered_in_section=sec, status=ScoreStatus.SCORED, raw_score=Decimal('15.0'))

    # Attempting to save structure without override reason raises ValidationError
    new_components = [
        {'kind': ComponentKind.QUIZ, 'weight': Decimal('10.00'), 'name': 'Quizzes', 'order': 1},
        {'kind': ComponentKind.CLASS_WORK, 'weight': Decimal('30.00'), 'name': 'Class Work', 'order': 2},
        {'kind': ComponentKind.EXAM, 'weight': Decimal('60.00'), 'name': 'Exams', 'order': 3},
    ]
    with pytest.raises(ValidationError, match="override reason is required"):
        save_assessment_structure(term, grade, new_components, head, reason="")

    # Saving with override reason succeeds and logs grades.setup_modified
    save_assessment_structure(term, grade, new_components, head, reason="Rebalancing quiz component per ministry directive")

    event = AuditEvent.objects.filter(event_type='grades.setup_modified').first()
    assert event is not None
    assert event.metadata['reason'] == "Rebalancing quiz component per ministry directive"


# ==============================================================================
# 6. ASSESSMENT ITEMS SERVICE & PROTECTED FK TESTS
# ==============================================================================

@pytest.mark.django_db
def test_save_assessment_items_rules_and_fk_protection(service_base_data):
    """
    Asserts save_assessment_items enforces subject assignment, active subject,
    positive max_score, and blocks deletion of items with scores (Foreign Key on_delete=PROTECT).
    """
    term = service_base_data['term']
    grade = service_base_data['grade']
    head = service_base_data['head_teacher']
    math = service_base_data['math']
    inactive_subj = service_base_data['inactive_subj']
    student = service_base_data['student']
    sec = service_base_data['section']

    components = [
        {'kind': ComponentKind.QUIZ, 'weight': Decimal('20.00'), 'name': 'Quizzes', 'order': 1},
        {'kind': ComponentKind.CLASS_WORK, 'weight': Decimal('20.00'), 'name': 'Class Work', 'order': 2},
        {'kind': ComponentKind.EXAM, 'weight': Decimal('60.00'), 'name': 'Exams', 'order': 3},
    ]
    struct = save_assessment_structure(term, grade, components, head)
    comp_quiz = struct.components.get(kind=ComponentKind.QUIZ)

    # 1. Inactive subject rejected
    with pytest.raises(ValidationError, match="is not active"):
        save_assessment_items(struct, inactive_subj, [
            {'component': comp_quiz, 'name': 'Test 1', 'max_score': Decimal('20.0')}
        ], head)

    # 2. Positive max_score enforced
    with pytest.raises(ValidationError, match="max_score must be positive"):
        save_assessment_items(struct, math, [
            {'component': comp_quiz, 'name': 'Test 1', 'max_score': Decimal('0.0')}
        ], head)

    # 3. Successful save
    saved = save_assessment_items(struct, math, [
        {'component': comp_quiz, 'name': 'Quiz 1', 'max_score': Decimal('20.0'), 'order': 1},
        {'component': comp_quiz, 'name': 'Quiz 2', 'max_score': Decimal('20.0'), 'order': 2},
    ], head)
    assert len(saved) == 2
    item1 = saved[0]

    # Record score on item1
    StudentScore.objects.create(
        student=student,
        assessment_item=item1,
        entered_in_section=sec,
        status=ScoreStatus.SCORED,
        raw_score=Decimal('18.0')
    )

    # 4. Attempt to delete item1 by omitting it raises ValidationError in service
    with pytest.raises(ValidationError, match="Cannot delete assessment item 'Quiz 1' because student scores are recorded"):
        save_assessment_items(struct, math, [
            {'id': saved[1].id, 'component': comp_quiz, 'name': 'Quiz 2', 'max_score': Decimal('20.0')}
        ], head)

    # 5. Direct ORM delete of item1 raises ProtectedError (FK on_delete=models.PROTECT)
    with pytest.raises(ProtectedError):
        item1.delete()

    # 6. Changing max_score on item1 requires grades.override + reason
    with pytest.raises(ValidationError, match="override reason is required to change max_score"):
        save_assessment_items(struct, math, [
            {'id': item1.id, 'component': comp_quiz, 'name': 'Quiz 1', 'max_score': Decimal('25.0')},
            {'id': saved[1].id, 'component': comp_quiz, 'name': 'Quiz 2', 'max_score': Decimal('20.0')},
        ], head, reason="")

    # With override reason, modification succeeds and writes grades.setup_modified
    save_assessment_items(struct, math, [
        {'id': item1.id, 'component': comp_quiz, 'name': 'Quiz 1', 'max_score': Decimal('25.0')},
        {'id': saved[1].id, 'component': comp_quiz, 'name': 'Quiz 2', 'max_score': Decimal('20.0')},
    ], head, reason="Re-scored out of 25 due to bonus question")

    item1.refresh_from_db()
    assert item1.max_score == Decimal('25.0')


# ==============================================================================
# 7. STRUCTURE READINESS TESTS
# ==============================================================================

@pytest.mark.django_db
def test_structure_readiness_exact_messages(service_base_data, standard_scale):
    """Asserts structure_readiness returns exact required error messages and returns [] when ready."""
    term = service_base_data['term']
    grade = service_base_data['grade']
    head = service_base_data['head_teacher']
    math = service_base_data['math']

    # 1. Structure with missing components
    struct = AssessmentStructure.objects.create(
        academic_year=term.academic_year,
        term=term,
        grade_level=grade
    )
    c_quiz = AssessmentComponent.objects.create(structure=struct, kind=ComponentKind.QUIZ, name='Quiz', weight=Decimal('40.0'), order=1)

    problems = structure_readiness(struct, math, standard_scale)
    # Missing CLASS_WORK, EXAM, weights total 40 != 100, 0 items for Quiz
    assert any("is missing required component kind CLASS_WORK" in p for p in problems)
    assert any("is missing required component kind EXAM" in p for p in problems)
    assert f"Grading configuration incomplete: Component weights for Mathematics in Grade 7 total 40%, but must equal exactly 100%." in problems
    assert "Grading configuration incomplete: Component 'Quiz' has 0 assessment items defined for Mathematics." in problems

    # 2. Add other components to reach 100%
    c_cw = AssessmentComponent.objects.create(structure=struct, kind=ComponentKind.CLASS_WORK, name='Class Work', weight=Decimal('20.0'), order=2)
    c_exam = AssessmentComponent.objects.create(structure=struct, kind=ComponentKind.EXAM, name='Exam', weight=Decimal('40.0'), order=3)

    # Add items for each component
    AssessmentItem.objects.create(component=c_quiz, subject=math, name='Quiz 1', max_score=Decimal('20.0'))
    AssessmentItem.objects.create(component=c_cw, subject=math, name='CW 1', max_score=Decimal('20.0'))
    AssessmentItem.objects.create(component=c_exam, subject=math, name='Final Exam', max_score=Decimal('60.0'))

    # Fully complete configuration returns []
    assert structure_readiness(struct, math, standard_scale) == []

    # If no active scale exists
    standard_scale.is_active = False
    standard_scale.save()
    no_scale_problems = structure_readiness(struct, math)
    assert f"Grading configuration incomplete: No active Grade Scale configured for Academic Year {term.academic_year.name}." in no_scale_problems
