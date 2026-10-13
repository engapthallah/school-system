import datetime
from decimal import Decimal
import pytest
from django.db import connection, transaction, IntegrityError, DatabaseError
from django.contrib.auth import get_user_model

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
# 1. GRADE BAND & EXCLUSION CONSTRAINT TESTS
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
def test_exactly_100_score_matches_top_band(grading_base_data):
    """Tests that score 100.0 maps to top band using numrange containment check."""
    scale = GradeScale.objects.create(
        academic_year=grading_base_data['academic_year'],
        name='Boundary Scale',
        pass_mark=Decimal('50.0')
    )
    GradeBand.objects.create(scale=scale, letter='B', min_score=Decimal('80.0'), max_score=Decimal('90.0'), bounds='[)', order=2)
    top_band = GradeBand.objects.create(scale=scale, letter='A', min_score=Decimal('90.0'), max_score=Decimal('100.0'), bounds='[]', order=1)

    # Query using PostgreSQL numrange containment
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
# 2. STUDENT SCORE CONSTRAINTS TESTS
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
# 3. TERM GRADE SNAPSHOT & APPEND-ONLY TRIGGER TESTS
# ==============================================================================

@pytest.mark.django_db(transaction=True)
def test_snapshot_superseding_complete_incomplete_exempt_succeeds(grading_base_data):
    """
    Tests that superseding an existing snapshot works for:
    - COMPLETE snapshot
    - INCOMPLETE snapshot (where final score is NULL)
    - EXEMPT snapshot (where final score is NULL)
    by flipping is_current TRUE -> FALSE, then creating version 2 with is_current=TRUE.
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
    # Supersede COMPLETE: flip is_current to False, insert v2
    s_complete.is_current = False
    s_complete.save(update_fields=['is_current'])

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
    assert not TermGradeSnapshot.objects.get(pk=s_complete.pk).is_current

    # Cleanup for next student
    student_inc = Student.objects.create(
        admission_number='GRD-0002',
        first_name='Fatima',
        last_name='Hassan',
        date_of_birth=datetime.date(2018, 2, 2),
        gender='FEMALE'
    )

    # 2. INCOMPLETE Snapshot (null scores)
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
    # Supersede INCOMPLETE: flip is_current to False
    s_inc.is_current = False
    s_inc.save(update_fields=['is_current'])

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
    # Supersede EXEMPT: flip is_current to False
    s_ex.is_current = False
    s_ex.save(update_fields=['is_current'])

    s_ex_v2 = TermGradeSnapshot.objects.create(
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
        version=2,
        is_current=True,
        locked_by=data['user']
    )
    assert s_ex_v2.version == 2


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
    """Asserts partial unique on is_current and check constraints on TermGradeSnapshot."""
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
    TermGradeSnapshot.objects.create(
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
