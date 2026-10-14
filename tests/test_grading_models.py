import datetime
from decimal import Decimal
import pytest
from django.db import connection, transaction, IntegrityError, DatabaseError
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.academics.models import AcademicYear, Term, GradeLevel, Section, Shift, Subject
from apps.students.models import Student
from apps.grading.models import (
    GradeScale,
    GradeBand,
    AssessmentStructure,
    AssessmentComponent,
    AssessmentItem,
    ScoreSheet,
    StudentScore,
    TermGradeSnapshot,
    ScoreStatus,
    SheetStatus,
    SnapshotStatus,
    ComponentKind,
)

User = get_user_model()


@pytest.fixture
def grading_base_data(db):
    """Provides base academic and user hierarchy for grading model testing."""
    user = User.objects.create_user(
        phone_number='+252615999001',
        password='TestPassword123!',
        first_name='Grading',
        last_name='Admin'
    )
    ay = AcademicYear.objects.create(
        name='2026/2027 Grading AY',
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2027, 6, 30),
        is_current=True
    )
    term = Term.objects.create(
        academic_year=ay,
        name='Term 1 Grading',
        order=1,
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2026, 12, 15)
    )
    grade = GradeLevel.objects.create(
        name='Grade 1 Grading',
        short_code='G1-GRD',
        order=1
    )
    shift = Shift.objects.create(
        name='Morning Grading Shift',
        code='MORN-GRD',
        order=1
    )
    section = Section.objects.create(
        name='1A-GRD',
        grade_level=grade,
        academic_year=ay,
        shift=shift
    )
    subject = Subject.objects.create(
        name='Mathematics Grading',
        code='MATH-GRD'
    )
    student = Student.objects.create(
        admission_number='GRD-0001',
        first_name='Ahmed',
        last_name='Ali',
        date_of_birth=datetime.date(2018, 5, 12),
        gender='MALE'
    )
    return {
        'user': user,
        'academic_year': ay,
        'term': term,
        'grade_level': grade,
        'shift': shift,
        'section': section,
        'subject': subject,
        'student': student,
    }


# ==============================================================================
# 1. GRADE SCALE CONSTRAINTS TESTS
# ==============================================================================

@pytest.mark.django_db
def test_grade_scale_pass_mark_range_constraint(grading_base_data):
    """Asserts grade_scale_pass_mark_range rejects pass marks < 0 or > 100."""
    ay = grading_base_data['academic_year']

    # pass_mark < 0 must fail
    with pytest.raises(IntegrityError, match='grade_scale_pass_mark_range'):
        with transaction.atomic():
            GradeScale.objects.create(academic_year=ay, name='Invalid Low', pass_mark=Decimal('-5.0'), is_active=False)

    # pass_mark > 100 must fail
    with pytest.raises(IntegrityError, match='grade_scale_pass_mark_range'):
        with transaction.atomic():
            GradeScale.objects.create(academic_year=ay, name='Invalid High', pass_mark=Decimal('105.0'), is_active=False)

    # valid pass_mark succeeds
    valid_scale = GradeScale.objects.create(academic_year=ay, name='Valid Scale', pass_mark=Decimal('50.0'), is_active=False)
    assert valid_scale.pk is not None


@pytest.mark.django_db
def test_unique_active_grade_scale_per_year_partial_constraint(grading_base_data):
    """
    Asserts unique_active_grade_scale_per_year partial unique constraint:
    - Multiple active scales for the same academic year fail IntegrityError.
    - An active scale and an inactive scale for the same academic year succeed.
    - Multiple inactive scales for the same academic year succeed.
    """
    ay = grading_base_data['academic_year']

    # First active scale
    s1 = GradeScale.objects.create(academic_year=ay, name='Active Scale 1', pass_mark=Decimal('50.0'), is_active=True)
    assert s1.pk is not None

    # Second active scale for same year must fail
    with pytest.raises(IntegrityError, match='unique_active_grade_scale_per_year'):
        with transaction.atomic():
            GradeScale.objects.create(academic_year=ay, name='Active Scale 2', pass_mark=Decimal('50.0'), is_active=True)

    # Inactive scale for same year succeeds
    s_inactive1 = GradeScale.objects.create(academic_year=ay, name='Inactive Scale 1', pass_mark=Decimal('50.0'), is_active=False)
    assert s_inactive1.pk is not None

    # Second inactive scale for same year succeeds
    s_inactive2 = GradeScale.objects.create(academic_year=ay, name='Inactive Scale 2', pass_mark=Decimal('50.0'), is_active=False)
    assert s_inactive2.pk is not None


# ==============================================================================
# 2. GRADE BAND & EXCLUSION CONSTRAINT TESTS
# ==============================================================================

@pytest.mark.django_db(transaction=True)
def test_grade_band_exclusion_constraint_blocks_overlap(grading_base_data):
    """Asserts that overlapping score ranges within the same GradeScale raise IntegrityError."""
    scale = GradeScale.objects.create(
        academic_year=grading_base_data['academic_year'],
        name='Standard Primary Scale',
        pass_mark=Decimal('50.0')
    )
    # Band B: [80.0, 90.0)
    GradeBand.objects.create(
        scale=scale,
        letter='B',
        min_score=Decimal('80.0'),
        max_score=Decimal('90.0'),
        bounds='[)',
        order=2
    )

    # Attempting overlapping Band: [85.0, 95.0) within same scale must fail
    with pytest.raises(IntegrityError, match='prevent_grade_scale_band_overlap'):
        GradeBand.objects.create(
            scale=scale,
            letter='Overlap',
            min_score=Decimal('85.0'),
            max_score=Decimal('95.0'),
            bounds='[)',
            order=3
        )


@pytest.mark.django_db(transaction=True)
def test_grade_band_deferrable_allows_full_scale_replacement_in_transaction(grading_base_data):
    """Asserts that DEFERRED ExclusionConstraint allows deleting/replacing full band set in one atomic tx."""
    scale = GradeScale.objects.create(
        academic_year=grading_base_data['academic_year'],
        name='Replaceable Scale',
        pass_mark=Decimal('50.0')
    )
    # Insert initial set
    GradeBand.objects.create(scale=scale, letter='F', min_score=Decimal('0.0'), max_score=Decimal('50.0'), bounds='[)', order=1)
    GradeBand.objects.create(scale=scale, letter='P', min_score=Decimal('50.0'), max_score=Decimal('100.0'), bounds='[]', order=2)

    # Replace in atomic transaction with 3 bands
    with transaction.atomic():
        scale.bands.all().delete()
        GradeBand.objects.create(scale=scale, letter='F', min_score=Decimal('0.0'), max_score=Decimal('50.0'), bounds='[)', order=1)
        GradeBand.objects.create(scale=scale, letter='B', min_score=Decimal('50.0'), max_score=Decimal('80.0'), bounds='[)', order=2)
        GradeBand.objects.create(scale=scale, letter='A', min_score=Decimal('80.0'), max_score=Decimal('100.0'), bounds='[]', order=3)

    assert scale.bands.count() == 3


@pytest.mark.django_db
def test_grade_band_empty_band_rejected(grading_base_data):
    """Asserts CheckConstraint grade_band_max_gt_min rejects bands where max_score <= min_score."""
    scale = GradeScale.objects.create(
        academic_year=grading_base_data['academic_year'],
        name='Scale Empty Test',
        pass_mark=Decimal('50.0')
    )
    with pytest.raises(IntegrityError, match='grade_band_max_gt_min'):
        with transaction.atomic():
            GradeBand.objects.create(
                scale=scale,
                letter='Invalid',
                min_score=Decimal('70.0'),
                max_score=Decimal('70.0'),
                bounds='[)',
                order=1
            )


@pytest.mark.django_db
def test_grade_band_inclusive_upper_only_allowed_at_100(grading_base_data):
    """Asserts CheckConstraint grade_band_inclusive_upper_only_at_100 rejects '[]' when max_score != 100."""
    scale = GradeScale.objects.create(
        academic_year=grading_base_data['academic_year'],
        name='Scale Upper Check',
        pass_mark=Decimal('50.0')
    )
    # '[]' with max_score 90.0 must be rejected
    with pytest.raises(IntegrityError, match='grade_band_inclusive_upper_only_at_100'):
        with transaction.atomic():
            GradeBand.objects.create(
                scale=scale,
                letter='InvalidTop',
                min_score=Decimal('80.0'),
                max_score=Decimal('90.0'),
                bounds='[]',
                order=1
            )

    # '[]' with max_score 100.0 must succeed
    valid_top = GradeBand.objects.create(
        scale=scale,
        letter='A',
        min_score=Decimal('90.0'),
        max_score=Decimal('100.0'),
        bounds='[]',
        order=2
    )
    assert valid_top.pk is not None


@pytest.mark.django_db
def test_grade_band_uniqueness_constraints(grading_base_data):
    """Asserts UniqueConstraint for (scale, letter) and (scale, order)."""
    scale = GradeScale.objects.create(
        academic_year=grading_base_data['academic_year'],
        name='Uniqueness Scale',
        pass_mark=Decimal('50.0')
    )
    GradeBand.objects.create(scale=scale, letter='A', min_score=Decimal('90.0'), max_score=Decimal('100.0'), bounds='[]', order=1)

    # Duplicate letter under same scale fails
    with pytest.raises(IntegrityError, match='unique_grade_band_letter_per_scale'):
        with transaction.atomic():
            GradeBand.objects.create(scale=scale, letter='A', min_score=Decimal('80.0'), max_score=Decimal('90.0'), bounds='[)', order=2)

    # Duplicate order under same scale fails
    with pytest.raises(IntegrityError, match='unique_grade_band_order_per_scale'):
        with transaction.atomic():
            GradeBand.objects.create(scale=scale, letter='B', min_score=Decimal('80.0'), max_score=Decimal('90.0'), bounds='[)', order=1)


@pytest.mark.django_db
def test_band_data_boundary_numrange_containment_at_100(grading_base_data):
    """Checks band data boundaries: asserts PostgreSQL numrange containment @> maps 100.0 to top band."""
    scale = GradeScale.objects.create(
        academic_year=grading_base_data['academic_year'],
        name='Boundary Scale',
        pass_mark=Decimal('50.0')
    )
    GradeBand.objects.create(scale=scale, letter='B', min_score=Decimal('80.0'), max_score=Decimal('90.0'), bounds='[)', order=2)
    GradeBand.objects.create(scale=scale, letter='A', min_score=Decimal('90.0'), max_score=Decimal('100.0'), bounds='[]', order=1)

    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT letter FROM grading_gradeband
            WHERE scale_id = %s
              AND numrange(min_score, max_score, bounds) @> %s::numeric;
        """, [str(scale.id), '100.0'])
        row = cursor.fetchone()
        assert row is not None
        assert row[0] == 'A'


# ==============================================================================
# 3. ASSESSMENT STRUCTURE & COMPONENT CONSTRAINTS TESTS
# ==============================================================================

@pytest.mark.django_db
def test_assessment_structure_unique_per_term_grade(grading_base_data):
    """Asserts unique_assessment_structure_per_term_grade prevents duplicates for (term, grade_level)."""
    data = grading_base_data
    AssessmentStructure.objects.create(
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level']
    )

    with pytest.raises(IntegrityError, match='unique_assessment_structure_per_term_grade'):
        with transaction.atomic():
            AssessmentStructure.objects.create(
                academic_year=data['academic_year'],
                term=data['term'],
                grade_level=data['grade_level']
            )


@pytest.mark.django_db
def test_assessment_component_constraints(grading_base_data):
    """Asserts weight positive, kind valid, and unique kind per structure."""
    data = grading_base_data
    structure = AssessmentStructure.objects.create(
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level']
    )

    # 1. Weight <= 0 fails
    with pytest.raises(IntegrityError, match='assessment_component_weight_positive'):
        with transaction.atomic():
            AssessmentComponent.objects.create(
                structure=structure,
                name='Invalid Weight',
                kind=ComponentKind.QUIZ,
                weight=Decimal('0.0'),
                order=1
            )

    # 2. Weight > 100 fails
    with pytest.raises(IntegrityError, match='assessment_component_weight_positive'):
        with transaction.atomic():
            AssessmentComponent.objects.create(
                structure=structure,
                name='Invalid Weight High',
                kind=ComponentKind.QUIZ,
                weight=Decimal('105.0'),
                order=1
            )

    # 3. Create valid QUIZ component
    c_quiz = AssessmentComponent.objects.create(
        structure=structure,
        name='Quizzes',
        kind=ComponentKind.QUIZ,
        weight=Decimal('20.0'),
        order=1
    )
    assert c_quiz.pk is not None

    # 4. Duplicate kind under same structure fails
    with pytest.raises(IntegrityError, match='unique_component_kind_per_structure'):
        with transaction.atomic():
            AssessmentComponent.objects.create(
                structure=structure,
                name='Second Quiz Component',
                kind=ComponentKind.QUIZ,
                weight=Decimal('20.0'),
                order=2
            )

    # 5. Invalid kind fails CheckConstraint
    with pytest.raises(IntegrityError, match='assessment_component_kind_valid'):
        with transaction.atomic():
            AssessmentComponent.objects.create(
                structure=structure,
                name='Invalid Kind',
                kind='UNKNOWN_KIND',
                weight=Decimal('20.0'),
                order=3
            )


@pytest.mark.django_db
def test_assessment_item_constraints(grading_base_data):
    """Asserts assessment_item_max_score_positive and unique name per (component, subject)."""
    data = grading_base_data
    structure = AssessmentStructure.objects.create(
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level']
    )
    comp = AssessmentComponent.objects.create(
        structure=structure,
        name='Quizzes',
        kind=ComponentKind.QUIZ,
        weight=Decimal('20.0'),
        order=1
    )

    # 1. max_score <= 0 fails
    with pytest.raises(IntegrityError, match='assessment_item_max_score_positive'):
        with transaction.atomic():
            AssessmentItem.objects.create(
                component=comp,
                subject=data['subject'],
                name='Zero Score Item',
                max_score=Decimal('0.0'),
                order=1
            )

    # 2. Valid item succeeds
    i1 = AssessmentItem.objects.create(
        component=comp,
        subject=data['subject'],
        name='Quiz 1',
        max_score=Decimal('20.0'),
        order=1
    )
    assert i1.pk is not None

    # 3. Duplicate name under (component, subject) fails
    with pytest.raises(IntegrityError, match='unique_item_name_per_component_subject'):
        with transaction.atomic():
            AssessmentItem.objects.create(
                component=comp,
                subject=data['subject'],
                name='Quiz 1',
                max_score=Decimal('20.0'),
                order=2
            )


# ==============================================================================
# 4. SCORE SHEET CONSTRAINTS TESTS
# ==============================================================================

@pytest.mark.django_db
def test_scoresheet_constraints(grading_base_data):
    """Asserts unique_scoresheet_per_section_term_subject and scoresheet_status_valid."""
    data = grading_base_data

    # 1. Create valid DRAFT sheet
    sheet = ScoreSheet.objects.create(
        section=data['section'],
        term=data['term'],
        subject=data['subject'],
        status=SheetStatus.DRAFT
    )
    assert sheet.pk is not None

    # 2. Duplicate (section, term, subject) fails
    with pytest.raises(IntegrityError, match='unique_scoresheet_per_section_term_subject'):
        with transaction.atomic():
            ScoreSheet.objects.create(
                section=data['section'],
                term=data['term'],
                subject=data['subject'],
                status=SheetStatus.DRAFT
            )

    # 3. Invalid status fails CheckConstraint
    with pytest.raises(IntegrityError, match='scoresheet_status_valid'):
        with transaction.atomic():
            # Use another subject for testing status check
            sub2 = Subject.objects.create(name='Science Grading', code='SCI-GRD')
            ScoreSheet.objects.create(
                section=data['section'],
                term=data['term'],
                subject=sub2,
                status='UNKNOWN_STATUS'
            )

    # 4. Status stamps constraint: DRAFT with locked_at fails
    sub3 = Subject.objects.create(name='Subject Three', code='SUB-3')
    with pytest.raises(IntegrityError, match='scoresheet_status_stamps_valid'):
        with transaction.atomic():
            ScoreSheet.objects.create(
                section=data['section'],
                term=data['term'],
                subject=sub3,
                status=SheetStatus.DRAFT,
                locked_at=timezone.now()
            )

    # 5. Status stamps constraint: SUBMITTED without submitted_at fails
    sub4 = Subject.objects.create(name='Subject Four', code='SUB-4')
    with pytest.raises(IntegrityError, match='scoresheet_status_stamps_valid'):
        with transaction.atomic():
            ScoreSheet.objects.create(
                section=data['section'],
                term=data['term'],
                subject=sub4,
                status=SheetStatus.SUBMITTED,
                submitted_at=None,
                submitted_by=data['user']
            )

    # 6. Status stamps constraint: SUBMITTED with locked_at fails
    sub5 = Subject.objects.create(name='Subject Five', code='SUB-5')
    with pytest.raises(IntegrityError, match='scoresheet_status_stamps_valid'):
        with transaction.atomic():
            ScoreSheet.objects.create(
                section=data['section'],
                term=data['term'],
                subject=sub5,
                status=SheetStatus.SUBMITTED,
                submitted_at=timezone.now(),
                submitted_by=data['user'],
                locked_at=timezone.now()
            )

    # 7. Status stamps constraint: LOCKED without locked_at fails
    sub6 = Subject.objects.create(name='Subject Six', code='SUB-6')
    with pytest.raises(IntegrityError, match='scoresheet_status_stamps_valid'):
        with transaction.atomic():
            ScoreSheet.objects.create(
                section=data['section'],
                term=data['term'],
                subject=sub6,
                status=SheetStatus.LOCKED,
                submitted_at=timezone.now(),
                locked_at=None
            )


# ==============================================================================
# 5. STUDENT SCORE CONSTRAINTS TESTS
# ==============================================================================

@pytest.fixture
def assessment_item_setup(grading_base_data):
    """Sets up an assessment item for testing score constraints."""
    structure = AssessmentStructure.objects.create(
        academic_year=grading_base_data['academic_year'],
        term=grading_base_data['term'],
        grade_level=grading_base_data['grade_level']
    )
    comp = AssessmentComponent.objects.create(
        structure=structure,
        name='Quiz',
        kind=ComponentKind.QUIZ,
        weight=Decimal('20.0'),
        order=1
    )
    item = AssessmentItem.objects.create(
        component=comp,
        subject=grading_base_data['subject'],
        name='Quiz 1',
        max_score=Decimal('20.0'),
        order=1
    )
    return item


@pytest.mark.django_db
def test_student_score_raw_score_matches_status_constraint(grading_base_data, assessment_item_setup):
    """Asserts studentscore_raw_score_matches_status constraint."""
    item = assessment_item_setup
    student = grading_base_data['student']
    sec = grading_base_data['section']

    # 1. SCORED without raw_score must fail
    with pytest.raises(IntegrityError, match='studentscore_raw_score_matches_status'):
        with transaction.atomic():
            StudentScore.objects.create(
                student=student,
                assessment_item=item,
                entered_in_section=sec,
                status=ScoreStatus.SCORED,
                raw_score=None
            )

    # 2. ABSENT with raw_score must fail
    with pytest.raises(IntegrityError, match='studentscore_raw_score_matches_status'):
        with transaction.atomic():
            StudentScore.objects.create(
                student=student,
                assessment_item=item,
                entered_in_section=sec,
                status=ScoreStatus.ABSENT,
                raw_score=Decimal('15.0')
            )

    # 3. Valid SCORED with score succeeds
    s1 = StudentScore.objects.create(
        student=student,
        assessment_item=item,
        entered_in_section=sec,
        status=ScoreStatus.SCORED,
        raw_score=Decimal('18.5')
    )
    assert s1.pk is not None


@pytest.mark.django_db
def test_student_score_excused_requires_reason(grading_base_data, assessment_item_setup):
    """Asserts studentscore_excused_requires_reason CheckConstraint."""
    item = assessment_item_setup
    student = grading_base_data['student']
    sec = grading_base_data['section']

    # EXCUSED with empty reason must fail
    with pytest.raises(IntegrityError, match='studentscore_excused_requires_reason'):
        with transaction.atomic():
            StudentScore.objects.create(
                student=student,
                assessment_item=item,
                entered_in_section=sec,
                status=ScoreStatus.EXCUSED,
                raw_score=None,
                reason=''
            )

    # EXCUSED with whitespace-only reason must fail
    with pytest.raises(IntegrityError, match='studentscore_excused_requires_reason'):
        with transaction.atomic():
            StudentScore.objects.create(
                student=student,
                assessment_item=item,
                entered_in_section=sec,
                status=ScoreStatus.EXCUSED,
                raw_score=None,
                reason='   '
            )

    # EXCUSED with valid reason succeeds
    s = StudentScore.objects.create(
        student=student,
        assessment_item=item,
        entered_in_section=sec,
        status=ScoreStatus.EXCUSED,
        raw_score=None,
        reason='Medical exemption documented'
    )
    assert s.pk is not None


@pytest.mark.django_db
def test_student_score_unique_student_item(grading_base_data, assessment_item_setup):
    """Asserts unique_student_assessment_score prevents duplicate scores for (student, item)."""
    item = assessment_item_setup
    student = grading_base_data['student']
    sec = grading_base_data['section']

    StudentScore.objects.create(
        student=student,
        assessment_item=item,
        entered_in_section=sec,
        status=ScoreStatus.SCORED,
        raw_score=Decimal('10.0')
    )

    with pytest.raises(IntegrityError, match='unique_student_assessment_score'):
        with transaction.atomic():
            StudentScore.objects.create(
                student=student,
                assessment_item=item,
                entered_in_section=sec,
                status=ScoreStatus.SCORED,
                raw_score=Decimal('12.0')
            )


# ==============================================================================
# 6. TERM GRADE SNAPSHOT & APPEND-ONLY TRIGGER TESTS
# ==============================================================================

@pytest.mark.django_db(transaction=True)
def test_snapshot_supersede_method_succeeds(grading_base_data):
    """
    Tests that snapshot.supersede() atomically marks is_current=False via queryset update,
    satisfying the append-only trigger for COMPLETE, INCOMPLETE, and EXEMPT snapshots.
    """
    data = grading_base_data
    scale_json = {'bands': [{'letter': 'A', 'min': 90, 'max': 100}]}
    weights_json = {'components': [{'name': 'Quiz', 'weight': 20}]}

    # 1. COMPLETE Snapshot
    s_complete = TermGradeSnapshot.objects.create(
        student=data['student'],
        subject=data['subject'],
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level'],
        section=data['section'],
        status=SnapshotStatus.COMPLETE,
        final_numeric_score=Decimal('92.5'),
        final_letter_grade='A',
        scale_snapshot=scale_json,
        weights_snapshot=weights_json,
        version=1,
        is_current=True,
        locked_by=data['user']
    )
    # Supersede via model method
    s_complete.supersede()
    assert not s_complete.is_current
    assert not TermGradeSnapshot.objects.get(pk=s_complete.pk).is_current

    # Create version 2
    s_complete_v2 = TermGradeSnapshot.objects.create(
        student=data['student'],
        subject=data['subject'],
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level'],
        section=data['section'],
        status=SnapshotStatus.COMPLETE,
        final_numeric_score=Decimal('95.0'),
        final_letter_grade='A',
        scale_snapshot=scale_json,
        weights_snapshot=weights_json,
        version=2,
        is_current=True,
        locked_by=data['user']
    )
    assert s_complete_v2.version == 2

    # 2. INCOMPLETE Snapshot (null scores)
    student_inc = Student.objects.create(
        admission_number='GRD-0002',
        first_name='Fatima',
        last_name='Hassan',
        date_of_birth=datetime.date(2018, 2, 2),
        gender='FEMALE'
    )
    s_inc = TermGradeSnapshot.objects.create(
        student=student_inc,
        subject=data['subject'],
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level'],
        section=data['section'],
        status=SnapshotStatus.INCOMPLETE,
        final_numeric_score=None,
        final_letter_grade='',
        scale_snapshot=scale_json,
        weights_snapshot=weights_json,
        version=1,
        is_current=True,
        locked_by=data['user']
    )
    s_inc.supersede()
    assert not s_inc.is_current

    s_inc_v2 = TermGradeSnapshot.objects.create(
        student=student_inc,
        subject=data['subject'],
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level'],
        section=data['section'],
        status=SnapshotStatus.COMPLETE,
        final_numeric_score=Decimal('82.0'),
        final_letter_grade='B',
        scale_snapshot=scale_json,
        weights_snapshot=weights_json,
        version=2,
        is_current=True,
        locked_by=data['user']
    )
    assert s_inc_v2.version == 2

    # 3. EXEMPT Snapshot (null scores)
    student_ex = Student.objects.create(
        admission_number='GRD-0003',
        first_name='Omar',
        last_name='Yusuf',
        date_of_birth=datetime.date(2018, 3, 3),
        gender='MALE'
    )
    s_ex = TermGradeSnapshot.objects.create(
        student=student_ex,
        subject=data['subject'],
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level'],
        section=data['section'],
        status=SnapshotStatus.EXEMPT,
        final_numeric_score=None,
        final_letter_grade='',
        scale_snapshot=scale_json,
        weights_snapshot=weights_json,
        version=1,
        is_current=True,
        locked_by=data['user']
    )
    s_ex.supersede()
    assert not s_ex.is_current

    s_ex_v2 = TermGradeSnapshot.objects.create(
        student=student_ex,
        subject=data['subject'],
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level'],
        section=data['section'],
        status=SnapshotStatus.COMPLETE,
        final_numeric_score=Decimal('75.0'),
        final_letter_grade='C',
        scale_snapshot=scale_json,
        weights_snapshot=weights_json,
        version=2,
        is_current=True,
        locked_by=data['user']
    )
    assert s_ex_v2.version == 2


@pytest.mark.django_db
def test_snapshot_save_method_raises_permission_error(grading_base_data):
    """Asserts that attempting to call .save() on an existing snapshot raises PermissionError."""
    data = grading_base_data
    snap = TermGradeSnapshot.objects.create(
        student=data['student'],
        subject=data['subject'],
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level'],
        section=data['section'],
        status=SnapshotStatus.COMPLETE,
        final_numeric_score=Decimal('90.0'),
        final_letter_grade='A',
        scale_snapshot={'bands': []},
        weights_snapshot={'components': []},
        version=1,
        is_current=True,
        locked_by=data['user']
    )

    with pytest.raises(PermissionError, match='append-only. Direct updates via save'):
        snap.final_numeric_score = Decimal('95.0')
        snap.save()


@pytest.mark.django_db(transaction=True)
def test_snapshot_trigger_blocks_modifying_data_columns(grading_base_data):
    """Asserts that attempting to modify scores, status, or any data column raises DB trigger exception."""
    data = grading_base_data
    snap = TermGradeSnapshot.objects.create(
        student=data['student'],
        subject=data['subject'],
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level'],
        section=data['section'],
        status=SnapshotStatus.COMPLETE,
        final_numeric_score=Decimal('90.0'),
        final_letter_grade='A',
        scale_snapshot={'bands': []},
        weights_snapshot={'components': []},
        version=1,
        is_current=True,
        locked_by=data['user']
    )

    # Direct raw SQL update to tamper with final_numeric_score must fail at DB trigger
    with pytest.raises(DatabaseError, match='Modifying snapshot data is prohibited'):
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE grading_termgradesnapshot SET final_numeric_score = 99.0 WHERE id = %s;",
                [str(snap.id)]
            )

    # Direct raw SQL update to tamper with status must fail at DB trigger
    with pytest.raises(DatabaseError, match='Modifying snapshot data is prohibited'):
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE grading_termgradesnapshot SET status = 'EXEMPT' WHERE id = %s;",
                [str(snap.id)]
            )


@pytest.mark.django_db(transaction=True)
def test_snapshot_trigger_and_python_block_delete(grading_base_data):
    """Asserts both Python-level and PostgreSQL trigger block DELETE on TermGradeSnapshot."""
    data = grading_base_data
    snap = TermGradeSnapshot.objects.create(
        student=data['student'],
        subject=data['subject'],
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level'],
        section=data['section'],
        status=SnapshotStatus.COMPLETE,
        final_numeric_score=Decimal('85.0'),
        final_letter_grade='B',
        scale_snapshot={'bands': []},
        weights_snapshot={'components': []},
        version=1,
        is_current=True,
        locked_by=data['user']
    )

    # 1. Python delete raises PermissionError
    with pytest.raises(PermissionError, match='append-only and cannot be deleted'):
        snap.delete()

    # 2. Raw SQL delete raises DatabaseError from PostgreSQL trigger
    with pytest.raises(DatabaseError, match='DELETE operations are prohibited'):
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM grading_termgradesnapshot WHERE id = %s;",
                [str(snap.id)]
            )


@pytest.mark.django_db
def test_snapshot_constraints_enforcement(grading_base_data):
    """Asserts partial unique on is_current, unique version, and check constraints on TermGradeSnapshot."""
    data = grading_base_data
    scale_json = {'bands': []}
    weights_json = {'components': []}

    # 1. COMPLETE requires non-null numeric score and non-empty letter grade
    with pytest.raises(IntegrityError, match='termgradesnapshot_score_matches_status'):
        with transaction.atomic():
            TermGradeSnapshot.objects.create(
                student=data['student'],
                subject=data['subject'],
                academic_year=data['academic_year'],
                term=data['term'],
                grade_level=data['grade_level'],
                section=data['section'],
                status=SnapshotStatus.COMPLETE,
                final_numeric_score=None,
                final_letter_grade='',
                scale_snapshot=scale_json,
                weights_snapshot=weights_json,
                version=1,
                is_current=True
            )

    # 2. INCOMPLETE requires null score and empty letter
    with pytest.raises(IntegrityError, match='termgradesnapshot_score_matches_status'):
        with transaction.atomic():
            TermGradeSnapshot.objects.create(
                student=data['student'],
                subject=data['subject'],
                academic_year=data['academic_year'],
                term=data['term'],
                grade_level=data['grade_level'],
                section=data['section'],
                status=SnapshotStatus.INCOMPLETE,
                final_numeric_score=Decimal('50.0'),
                final_letter_grade='E',
                scale_snapshot=scale_json,
                weights_snapshot=weights_json,
                version=1,
                is_current=True
            )

    # 3. Create valid active snapshot
    s1 = TermGradeSnapshot.objects.create(
        student=data['student'],
        subject=data['subject'],
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level'],
        section=data['section'],
        status=SnapshotStatus.COMPLETE,
        final_numeric_score=Decimal('88.0'),
        final_letter_grade='B',
        scale_snapshot=scale_json,
        weights_snapshot=weights_json,
        version=1,
        is_current=True
    )
    assert s1.pk is not None

    # 4. Attempting second active snapshot for same (student, subject, term) must fail partial unique constraint
    with pytest.raises(IntegrityError, match='unique_current_term_grade_snapshot'):
        with transaction.atomic():
            TermGradeSnapshot.objects.create(
                student=data['student'],
                subject=data['subject'],
                academic_year=data['academic_year'],
                term=data['term'],
                grade_level=data['grade_level'],
                section=data['section'],
                status=SnapshotStatus.COMPLETE,
                final_numeric_score=Decimal('90.0'),
                final_letter_grade='A',
                scale_snapshot=scale_json,
                weights_snapshot=weights_json,
                version=2,
                is_current=True
            )

    # 5. Duplicate (student, subject, term, version) fails unique_term_grade_snapshot_version
    s1.supersede()
    with pytest.raises(IntegrityError, match='unique_term_grade_snapshot_version'):
        with transaction.atomic():
            TermGradeSnapshot.objects.create(
                student=data['student'],
                subject=data['subject'],
                academic_year=data['academic_year'],
                term=data['term'],
                grade_level=data['grade_level'],
                section=data['section'],
                status=SnapshotStatus.COMPLETE,
                final_numeric_score=Decimal('90.0'),
                final_letter_grade='A',
                scale_snapshot=scale_json,
                weights_snapshot=weights_json,
                version=1,  # Duplicate version 1
                is_current=True
            )


@pytest.mark.django_db
def test_assessment_component_unique_name_per_structure(grading_base_data):
    """Asserts unique_component_name_per_structure rejects duplicate component names."""
    data = grading_base_data
    structure = AssessmentStructure.objects.create(
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level']
    )
    AssessmentComponent.objects.create(
        structure=structure,
        name='Quiz & Tests',
        kind=ComponentKind.QUIZ,
        weight=Decimal('20.0'),
        order=1
    )
    with pytest.raises(IntegrityError, match='unique_component_name_per_structure'):
        with transaction.atomic():
            AssessmentComponent.objects.create(
                structure=structure,
                name='Quiz & Tests',
                kind=ComponentKind.CLASS_WORK,
                weight=Decimal('20.0'),
                order=2
            )


@pytest.mark.django_db
def test_grade_band_score_range_and_bounds_valid_constraints(grading_base_data):
    """Asserts grade_band_score_range and grade_band_bounds_valid CheckConstraints."""
    scale = GradeScale.objects.create(
        academic_year=grading_base_data['academic_year'],
        name='Score Range Test Scale',
        pass_mark=Decimal('50.0')
    )
    # min_score < 0 fails
    with pytest.raises(IntegrityError, match='grade_band_score_range'):
        with transaction.atomic():
            GradeBand.objects.create(
                scale=scale,
                letter='Neg',
                min_score=Decimal('-1.0'),
                max_score=Decimal('50.0'),
                bounds='[)',
                order=1
            )

    # max_score > 100 fails
    with pytest.raises(IntegrityError, match='grade_band_score_range'):
        with transaction.atomic():
            GradeBand.objects.create(
                scale=scale,
                letter='Over',
                min_score=Decimal('90.0'),
                max_score=Decimal('105.0'),
                bounds='[)',
                order=2
            )

    # invalid bounds string fails
    with pytest.raises(IntegrityError, match='grade_band_bounds_valid'):
        with transaction.atomic():
            GradeBand.objects.create(
                scale=scale,
                letter='BadBounds',
                min_score=Decimal('10.0'),
                max_score=Decimal('20.0'),
                bounds='(]',
                order=3
            )


@pytest.mark.django_db
def test_student_score_status_valid_and_non_negative(grading_base_data, assessment_item_setup):
    """Asserts studentscore_status_valid and studentscore_raw_score_non_negative CheckConstraints."""
    item = assessment_item_setup
    student = grading_base_data['student']
    sec = grading_base_data['section']

    # Invalid status fails
    with pytest.raises(IntegrityError, match='studentscore_status_valid'):
        with transaction.atomic():
            StudentScore.objects.create(
                student=student,
                assessment_item=item,
                entered_in_section=sec,
                status='INVALID',
                raw_score=None
            )

    # Negative raw score fails
    with pytest.raises(IntegrityError, match='studentscore_raw_score_non_negative'):
        with transaction.atomic():
            StudentScore.objects.create(
                student=student,
                assessment_item=item,
                entered_in_section=sec,
                status=ScoreStatus.SCORED,
                raw_score=Decimal('-5.0')
            )


@pytest.mark.django_db
def test_termgradesnapshot_status_valid(grading_base_data):
    """Asserts termgradesnapshot_status_valid CheckConstraint rejects invalid snapshot status."""
    data = grading_base_data
    with pytest.raises(IntegrityError, match='termgradesnapshot_status_valid'):
        with transaction.atomic():
            TermGradeSnapshot.objects.create(
                student=data['student'],
                subject=data['subject'],
                academic_year=data['academic_year'],
                term=data['term'],
                grade_level=data['grade_level'],
                section=data['section'],
                status='INVALID',
                final_numeric_score=None,
                final_letter_grade='',
                scale_snapshot={},
                weights_snapshot={},
                version=1,
                is_current=True
            )


@pytest.mark.django_db
def test_snapshot_supersede_raises_error_when_no_row_updated(grading_base_data):
    """
    Asserts snapshot.supersede() raises ValueError when no row was updated
    (e.g. already inactive) and does NOT mutate self.is_current.
    """
    data = grading_base_data
    snap = TermGradeSnapshot.objects.create(
        student=data['student'],
        subject=data['subject'],
        academic_year=data['academic_year'],
        term=data['term'],
        grade_level=data['grade_level'],
        section=data['section'],
        status=SnapshotStatus.COMPLETE,
        final_numeric_score=Decimal('90.0'),
        final_letter_grade='A',
        scale_snapshot={'bands': []},
        weights_snapshot={'components': []},
        version=1,
        is_current=True,
        locked_by=data['user']
    )
    # First supersede succeeds
    snap.supersede()
    assert snap.is_current is False

    # Second supersede on already inactive snapshot must raise ValueError
    with pytest.raises(ValueError, match="already inactive"):
        snap.supersede()

    # Unsaved instance supersede must raise ValueError
    unsaved = TermGradeSnapshot()
    unsaved.is_current = True
    with pytest.raises(ValueError, match="not found or already superseded"):
        unsaved.supersede()
    assert unsaved.is_current is True  # is_current is NOT changed on failure

