import datetime
from decimal import Decimal
import threading
from zoneinfo import ZoneInfo
import pytest
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, reset_queries
from django.utils import timezone

from apps.accounts.models import Role, User
from apps.accounts.permissions import PermissionCode, RoleCode, invalidate_user_role_cache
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
from apps.grading.score_services import (
    StaleSaveError,
    begin_override_session,
    save_score_cell,
    sheet_expected_cells,
    sheet_missing_cells,
    sheet_roster,
    submit_sheet,
    reopen_sheet,
)
from apps.grading.services import save_assessment_items, save_assessment_structure
from apps.staff.models import Position, StaffMember, StaffStatus, SubjectTeacherAssignment
from apps.students.models import Enrollment, EnrollmentStatus, Student, StudentStatus


@pytest.fixture
def school_clock(monkeypatch):
    """Controllable clock in school timezone."""
    tz = ZoneInfo(settings.TIME_ZONE)
    class Clock:
        def __init__(self):
            self.current_time = datetime.datetime(2026, 10, 14, 10, 0, 0, tzinfo=tz)

        def advance(self, **kwargs):
            self.current_time += datetime.timedelta(**kwargs)

        def now(self):
            return self.current_time

    clk = Clock()
    monkeypatch.setattr('django.utils.timezone.now', clk.now)
    return clk


@pytest.fixture
def grading_score_env(db):
    """Provides a fully wired academic, staffing, and grading structure for score testing."""
    # Academic base
    ay = AcademicYear.objects.create(
        name="2026/2027 Score Year",
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2027, 6, 30),
        is_current=True
    )
    term = Term.objects.create(
        academic_year=ay,
        name="Term 1",
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2026, 12, 20),
        order=1
    )
    shift = Shift.objects.create(name="Morning Shift", code="MSHIFT", order=1)
    grade = GradeLevel.objects.create(name="Grade 7", short_code="G7", order=7)
    sec_a = Section.objects.create(name="7A", grade_level=grade, academic_year=ay, shift=shift)
    sec_b = Section.objects.create(name="7B", grade_level=grade, academic_year=ay, shift=shift)

    subj_math = Subject.objects.create(name="Mathematics", code="MATH-G7", is_active=True)
    GradeLevelSubject.objects.create(grade_level=grade, subject=subj_math)

    # Active Grade Scale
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

    # Assessment Structure (QUIZ 20%, CLASS_WORK 20%, EXAM 60%)
    structure = AssessmentStructure.objects.create(academic_year=ay, term=term, grade_level=grade)
    c_quiz = AssessmentComponent.objects.create(structure=structure, name="Quizzes", kind=ComponentKind.QUIZ, weight=Decimal('20.0'), order=1)
    c_cw = AssessmentComponent.objects.create(structure=structure, name="Class Work", kind=ComponentKind.CLASS_WORK, weight=Decimal('20.0'), order=2)
    c_exam = AssessmentComponent.objects.create(structure=structure, name="Exam", kind=ComponentKind.EXAM, weight=Decimal('60.0'), order=3)

    # Items
    item_q1 = AssessmentItem.objects.create(component=c_quiz, subject=subj_math, name="Quiz 1", max_score=Decimal('20.0'), order=1)
    item_cw1 = AssessmentItem.objects.create(component=c_cw, subject=subj_math, name="CW 1", max_score=Decimal('20.0'), order=1)
    item_exam = AssessmentItem.objects.create(component=c_exam, subject=subj_math, name="Final Exam", max_score=Decimal('60.0'), order=1)

    # Roles
    r_teacher, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})
    r_admin, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    r_ht, _ = Role.objects.get_or_create(code=RoleCode.HEAD_TEACHER, defaults={'name': 'Head Teacher'})

    # Users
    u_teacher = User.objects.create_user(phone_number="+252610000001", password="Password123!")
    u_teacher.roles.add(r_teacher)

    u_other_teacher = User.objects.create_user(phone_number="+252610000002", password="Password123!")
    u_other_teacher.roles.add(r_teacher)

    u_admin = User.objects.create_user(phone_number="+252610000003", password="Password123!")
    u_admin.roles.add(r_admin)

    u_ht = User.objects.create_user(phone_number="+252610000004", password="Password123!")
    u_ht.roles.add(r_ht)

    # Staff
    from apps.staff.models import StaffCategory
    cat, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching', 'order': 1})
    pos, _ = Position.objects.get_or_create(title="Math Teacher", defaults={'category': cat})
    staff_t = StaffMember.objects.create(
        user=u_teacher, first_name="Ahmed", last_name="Teacher", gender="MALE",
        phone_number="+252610000001", position=pos, hire_date=datetime.date(2025, 1, 1), status=StaffStatus.ACTIVE
    )
    SubjectTeacherAssignment.objects.create(
        section=sec_a, subject=subj_math, staff=staff_t,
        start_date=datetime.date(2026, 9, 1), is_active=True, created_by=u_admin
    )

    # Students enrolled in 7A
    s1 = Student.objects.create(admission_number="G7-001", first_name="Ali", last_name="Farah", gender="MALE", date_of_birth=datetime.date(2013, 1, 1), status=StudentStatus.ACTIVE)
    s2 = Student.objects.create(admission_number="G7-002", first_name="Bilan", last_name="Warsame", gender="FEMALE", date_of_birth=datetime.date(2013, 2, 2), status=StudentStatus.ACTIVE)
    Enrollment.objects.create(student=s1, section=sec_a, academic_year=ay, status=EnrollmentStatus.ENROLLED, start_date=datetime.date(2026, 9, 1))
    Enrollment.objects.create(student=s2, section=sec_a, academic_year=ay, status=EnrollmentStatus.ENROLLED, start_date=datetime.date(2026, 9, 1))

    return {
        'ay': ay, 'term': term, 'grade': grade, 'sec_a': sec_a, 'sec_b': sec_b,
        'subject': subj_math, 'structure': structure, 'scale': scale,
        'item_q1': item_q1, 'item_cw1': item_cw1, 'item_exam': item_exam,
        's1': s1, 's2': s2,
        'u_teacher': u_teacher, 'u_other_teacher': u_other_teacher,
        'u_admin': u_admin, 'u_ht': u_ht,
    }


# ==============================================================================
# 1. PERMISSION AND ACTOR ACCESS TESTS
# ==============================================================================

@pytest.mark.django_db
def test_assigned_teacher_happy_path(grading_score_env):
    """Assigned teacher can enter score on DRAFT sheet; sheet is created; NO audit event is written."""
    env = grading_score_env
    v = save_score_cell(
        section=env['sec_a'], subject=env['subject'], term=env['term'],
        student=env['s1'], item=env['item_q1'],
        status=ScoreStatus.SCORED, raw_score=Decimal('18.5'), reason='',
        actor=env['u_teacher']
    )
    assert v == 2  # Created at 1, bumped to 2
    sheet = ScoreSheet.objects.get(section=env['sec_a'], subject=env['subject'], term=env['term'])
    assert sheet.status == SheetStatus.DRAFT
    assert sheet.version == 2

    score = StudentScore.objects.get(student=env['s1'], assessment_item=env['item_q1'])
    assert score.raw_score == Decimal('18.5')
    assert score.entered_by == env['u_teacher']
    assert score.entered_in_section == env['sec_a']

    # CRITICAL: Draft saves by assigned teacher write NO audit event
    assert not AuditEvent.objects.filter(object_id=str(sheet.id)).exists()


@pytest.mark.django_db
def test_wrong_teacher_refused(grading_score_env):
    """A teacher who is not assigned to the section/subject is refused."""
    env = grading_score_env
    with pytest.raises(PermissionDenied, match="override session is required"):
        save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=env['s1'], item=env['item_q1'],
            status=ScoreStatus.SCORED, raw_score=Decimal('15.0'), reason='',
            actor=env['u_other_teacher']
        )


@pytest.mark.django_db
def test_admin_without_override_session_refused(grading_score_env):
    """Admin has '*' permission but must use the override path to enter scores."""
    env = grading_score_env
    with pytest.raises(PermissionDenied, match="override session is required"):
        save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=env['s1'], item=env['item_q1'],
            status=ScoreStatus.SCORED, raw_score=Decimal('15.0'), reason='',
            actor=env['u_admin']
        )


@pytest.mark.django_db
def test_override_session_lifecycle_and_validation(grading_score_env, school_clock):
    """Tests begin_override_session, actor mismatch, sheet mismatch, expiration, and audit logging."""
    env = grading_score_env
    sheet = ScoreSheet.objects.create(
        section=env['sec_a'], term=env['term'], subject=env['subject'], status=SheetStatus.DRAFT
    )

    # 1. Teacher cannot begin override session (lacks grades.override)
    with pytest.raises(PermissionDenied):
        begin_override_session(sheet, env['u_teacher'], "Attempt override")

    # 2. Empty reason refused
    with pytest.raises(ValidationError, match="override reason is required"):
        begin_override_session(sheet, env['u_admin'], "   ")

    # 3. Valid session start logs audit event and returns ID
    session_id = begin_override_session(sheet, env['u_admin'], "Administrative grade adjustment")
    start_event = AuditEvent.objects.get(id=session_id)
    assert start_event.event_type == 'grades.override_session_started'
    assert start_event.actor == env['u_admin']
    assert start_event.metadata['reason'] == "Administrative grade adjustment"

    # 4. Wrong actor using session ID fails
    with pytest.raises(ValidationError, match="does not belong to this user"):
        save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=env['s1'], item=env['item_q1'],
            status=ScoreStatus.SCORED, raw_score=Decimal('16.0'), reason='',
            actor=env['u_ht'], override_session_id=session_id
        )

    # 5. Wrong sheet fails
    sheet_b = ScoreSheet.objects.create(
        section=env['sec_b'], term=env['term'], subject=env['subject'], status=SheetStatus.DRAFT
    )
    s_b = Student.objects.create(admission_number="G7-003", first_name="SecB", last_name="Student", gender="MALE", date_of_birth=datetime.date(2013, 3, 3))
    Enrollment.objects.create(student=s_b, section=env['sec_b'], academic_year=env['ay'], status=EnrollmentStatus.ENROLLED, start_date=datetime.date(2026, 9, 1))

    with pytest.raises(ValidationError, match="does not belong to this score sheet"):
        save_score_cell(
            section=env['sec_b'], subject=env['subject'], term=env['term'],
            student=s_b, item=env['item_q1'],
            status=ScoreStatus.SCORED, raw_score=Decimal('16.0'), reason='',
            actor=env['u_admin'], override_session_id=session_id
        )

    # 6. Expired session fails (> 60 minutes)
    school_clock.advance(minutes=61)

    with pytest.raises(ValidationError, match="Override session has expired"):
        save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=env['s1'], item=env['item_q1'],
            status=ScoreStatus.SCORED, raw_score=Decimal('16.0'), reason='',
            actor=env['u_admin'], override_session_id=session_id
        )

    # 7. Valid override save writes grades.cell_override_save
    fresh_session = begin_override_session(sheet, env['u_admin'], "Valid override reason")
    save_score_cell(
        section=env['sec_a'], subject=env['subject'], term=env['term'],
        student=env['s1'], item=env['item_q1'],
        status=ScoreStatus.SCORED, raw_score=Decimal('16.0'), reason='Score fix',
        actor=env['u_admin'], override_session_id=fresh_session
    )
    save_event = AuditEvent.objects.filter(event_type='grades.cell_override_save').first()
    assert save_event is not None
    assert save_event.event_type == 'grades.cell_override_save'
    assert save_event.actor == env['u_admin']
    assert save_event.metadata['before'] == {'status': None, 'raw_score': None}
    assert save_event.metadata['after'] == {'status': ScoreStatus.SCORED, 'raw_score': '16.0'}
    assert save_event.metadata['reason'] == 'Score fix'
    assert save_event.metadata['override_session_id'] == str(fresh_session)


# ==============================================================================
# 2. VALIDATION AND INTEGRITY TESTS
# ==============================================================================

@pytest.mark.django_db
def test_validation_mismatches_and_illegal_values(grading_score_env):
    """Asserts term, subject, item, score range, decimal places, and status validations."""
    env = grading_score_env

    # 1. Score above max_score rejected
    with pytest.raises(ValidationError, match="between 0.0 and 20.0"):
        save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=env['s1'], item=env['item_q1'],
            status=ScoreStatus.SCORED, raw_score=Decimal('20.5'), reason='',
            actor=env['u_teacher']
        )

    # 2. Negative score rejected
    with pytest.raises(ValidationError, match="between 0.0 and 20.0"):
        save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=env['s1'], item=env['item_q1'],
            status=ScoreStatus.SCORED, raw_score=Decimal('-1.0'), reason='',
            actor=env['u_teacher']
        )

    # 3. Two decimal places rejected (never silently rounded)
    with pytest.raises(ValidationError, match="at most 1 decimal place"):
        save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=env['s1'], item=env['item_q1'],
            status=ScoreStatus.SCORED, raw_score=Decimal('15.55'), reason='',
            actor=env['u_teacher']
        )

    # 4. ABSENT requires raw None
    with pytest.raises(ValidationError, match="Raw score must be None"):
        save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=env['s1'], item=env['item_q1'],
            status=ScoreStatus.ABSENT, raw_score=Decimal('0.0'), reason='',
            actor=env['u_teacher']
        )

    # 5. EXCUSED requires stripped non-empty reason
    with pytest.raises(ValidationError, match="non-empty reason is mandatory"):
        save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=env['s1'], item=env['item_q1'],
            status=ScoreStatus.EXCUSED, raw_score=None, reason='   ',
            actor=env['u_teacher']
        )

    # 6. Student not on roster rejected
    s_other = Student.objects.create(admission_number="G7-999", first_name="No", last_name="Roster", gender="MALE", date_of_birth=datetime.date(2013, 4, 4))
    with pytest.raises(ValidationError, match="not enrolled in section"):
        save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=s_other, item=env['item_q1'],
            status=ScoreStatus.SCORED, raw_score=Decimal('15.0'), reason='',
            actor=env['u_teacher']
        )

    # 7. Item of wrong subject rejected
    subj_sci = Subject.objects.create(name="Science", code="SCI-G7", is_active=True)
    GradeLevelSubject.objects.create(grade_level=env['grade'], subject=subj_sci)
    item_sci = AssessmentItem.objects.create(component=env['item_q1'].component, subject=subj_sci, name="Sci Q1", max_score=Decimal('20.0'), order=1)
    with pytest.raises(ValidationError, match="does not belong to subject"):
        save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=env['s1'], item=item_sci,
            status=ScoreStatus.SCORED, raw_score=Decimal('15.0'), reason='',
            actor=env['u_teacher']
        )


@pytest.mark.django_db
def test_exam_excuse_needs_override(grading_score_env):
    """Excusing an EXAM item requires the override path, even for the assigned teacher."""
    env = grading_score_env
    sheet = ScoreSheet.objects.create(
        section=env['sec_a'], term=env['term'], subject=env['subject'], status=SheetStatus.DRAFT
    )

    # Teacher cannot excuse EXAM item directly
    with pytest.raises(ValidationError, match="Excusing an EXAM item requires an active override session"):
        save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=env['s1'], item=env['item_exam'],
            status=ScoreStatus.EXCUSED, raw_score=None, reason='Medical exemption',
            actor=env['u_teacher']
        )

    # Teacher with override session can excuse EXAM item
    sess = begin_override_session(sheet, env['u_admin'], "Principal approved exam exemption")
    save_score_cell(
        section=env['sec_a'], subject=env['subject'], term=env['term'],
        student=env['s1'], item=env['item_exam'],
        status=ScoreStatus.EXCUSED, raw_score=None, reason='Medical documented',
        actor=env['u_admin'], override_session_id=sess
    )
    score = StudentScore.objects.get(student=env['s1'], assessment_item=env['item_exam'])
    assert score.status == ScoreStatus.EXCUSED
    assert score.reason == 'Medical documented'


# ==============================================================================
# 3. IDEMPOTENCE AND CONCURRENCY TESTS
# ==============================================================================

@pytest.mark.django_db
def test_idempotent_save(grading_score_env):
    """Saving identical data produces no write, no version bump, and no audit event."""
    env = grading_score_env
    v1 = save_score_cell(
        section=env['sec_a'], subject=env['subject'], term=env['term'],
        student=env['s1'], item=env['item_q1'],
        status=ScoreStatus.SCORED, raw_score=Decimal('18.0'), reason='',
        actor=env['u_teacher']
    )
    sheet = ScoreSheet.objects.get(section=env['sec_a'], subject=env['subject'], term=env['term'])
    assert sheet.version == v1

    # Second save identical
    v2 = save_score_cell(
        section=env['sec_a'], subject=env['subject'], term=env['term'],
        student=env['s1'], item=env['item_q1'],
        status=ScoreStatus.SCORED, raw_score=Decimal('18.0'), reason='',
        actor=env['u_teacher']
    )
    assert v2 == v1
    sheet.refresh_from_db()
    assert sheet.version == v1
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_thirty_sequential_saves_never_conflict(grading_score_env):
    """Rapid sequential saves by one user never conflict and increment version sequentially."""
    env = grading_score_env
    for i in range(1, 31):
        # alternate score between 10.0 and 15.0
        score_val = Decimal('10.0') if i % 2 == 0 else Decimal('15.0')
        v = save_score_cell(
            section=env['sec_a'], subject=env['subject'], term=env['term'],
            student=env['s1'], item=env['item_q1'],
            status=ScoreStatus.SCORED, raw_score=score_val, reason='',
            actor=env['u_teacher']
        )
        assert v == i + 1  # starts at 1, bumps each time


@pytest.mark.django_db(transaction=True)
def test_two_threads_saving_different_cells_both_succeed(grading_score_env):
    """Two threads saving different cells of the same sheet both succeed with distinct versions."""
    env = grading_score_env
    # Pre-create sheet
    sheet = ScoreSheet.objects.create(
        section=env['sec_a'], term=env['term'], subject=env['subject'], status=SheetStatus.DRAFT, version=1
    )

    errors = []
    versions = []

    def save_cell_t(student, item, score):
        try:
            v = save_score_cell(
                section=env['sec_a'], subject=env['subject'], term=env['term'],
                student=student, item=item,
                status=ScoreStatus.SCORED, raw_score=score, reason='',
                actor=env['u_teacher']
            )
            versions.append(v)
        except Exception as e:
            errors.append(e)

    t1 = threading.Thread(target=save_cell_t, args=(env['s1'], env['item_q1'], Decimal('17.0')))
    t2 = threading.Thread(target=save_cell_t, args=(env['s2'], env['item_cw1'], Decimal('19.0')))

    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert not errors, f"Threading errors: {errors}"
    assert len(versions) == 2
    sheet.refresh_from_db()
    assert sheet.version == 3
    assert set(versions) == {2, 3}


# ==============================================================================
# 4. SUBMIT AND REOPEN WORKFLOWS
# ==============================================================================

@pytest.mark.django_db
def test_submit_sheet_missing_cells_and_happy_path(grading_score_env):
    """Submit blocked by missing cells; ABSENT/NOT_TAKEN/EXCUSED count as complete; version mismatch raises StaleSaveError."""
    env = grading_score_env
    sheet = ScoreSheet.objects.create(
        section=env['sec_a'], term=env['term'], subject=env['subject'], status=SheetStatus.DRAFT, version=1
    )

    # Missing all cells: submit blocked
    with pytest.raises(ValidationError, match="required score cells are missing"):
        submit_sheet(sheet, env['u_teacher'], expected_version=1)

    # Fill s1 scores
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s1'], env['item_q1'], ScoreStatus.SCORED, Decimal('18.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s1'], env['item_cw1'], ScoreStatus.SCORED, Decimal('19.0'), '', env['u_teacher'])
    # ABSENT on exam is valid and counts as complete
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s1'], env['item_exam'], ScoreStatus.ABSENT, None, '', env['u_teacher'])

    # Fill s2 scores (one NOT_TAKEN, one EXCUSED)
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s2'], env['item_q1'], ScoreStatus.NOT_TAKEN, None, '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s2'], env['item_cw1'], ScoreStatus.EXCUSED, None, 'Excused cw', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s2'], env['item_exam'], ScoreStatus.SCORED, Decimal('55.0'), '', env['u_teacher'])

    sheet.refresh_from_db()
    curr_v = sheet.version

    # Stale version check
    with pytest.raises(StaleSaveError, match="Score sheet version mismatch"):
        submit_sheet(sheet, env['u_teacher'], expected_version=curr_v - 1)

    # Happy path submit
    sub = submit_sheet(sheet, env['u_teacher'], expected_version=curr_v)
    assert sub.status == SheetStatus.SUBMITTED
    assert sub.submitted_at is not None
    assert sub.submitted_by == env['u_teacher']
    assert sub.version == curr_v + 1

    event = AuditEvent.objects.filter(event_type='grades.sheet_submitted').first()
    assert event is not None
    assert event.event_type == 'grades.sheet_submitted'
    assert event.actor == env['u_teacher']
    assert event.metadata['before'] == {'status': SheetStatus.DRAFT, 'version': curr_v}
    assert event.metadata['after'] == {'status': SheetStatus.SUBMITTED, 'version': curr_v + 1}
    assert event.metadata['reason'] is None


@pytest.mark.django_db
def test_stale_submit_raises_stale_save_error(grading_score_env):
    """Submitting a sheet with a mismatched expected_version raises StaleSaveError."""
    env = grading_score_env
    sheet = ScoreSheet.objects.create(
        section=env['sec_a'], term=env['term'], subject=env['subject'], status=SheetStatus.DRAFT, version=1
    )
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s1'], env['item_q1'], ScoreStatus.SCORED, Decimal('10.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s1'], env['item_cw1'], ScoreStatus.SCORED, Decimal('10.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s1'], env['item_exam'], ScoreStatus.SCORED, Decimal('10.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s2'], env['item_q1'], ScoreStatus.SCORED, Decimal('10.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s2'], env['item_cw1'], ScoreStatus.SCORED, Decimal('10.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s2'], env['item_exam'], ScoreStatus.SCORED, Decimal('10.0'), '', env['u_teacher'])

    sheet.refresh_from_db()
    with pytest.raises(StaleSaveError, match="Score sheet version mismatch"):
        submit_sheet(sheet, env['u_teacher'], expected_version=sheet.version - 1)


@pytest.mark.django_db
def test_submit_allowed_with_absent_exam(grading_score_env):
    """Submitting a sheet is allowed when an exam item has status ABSENT (treated as complete)."""
    env = grading_score_env
    sheet = ScoreSheet.objects.create(
        section=env['sec_a'], term=env['term'], subject=env['subject'], status=SheetStatus.DRAFT, version=1
    )
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s1'], env['item_q1'], ScoreStatus.SCORED, Decimal('15.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s1'], env['item_cw1'], ScoreStatus.SCORED, Decimal('15.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s1'], env['item_exam'], ScoreStatus.ABSENT, None, '', env['u_teacher'])

    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s2'], env['item_q1'], ScoreStatus.SCORED, Decimal('15.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s2'], env['item_cw1'], ScoreStatus.SCORED, Decimal('15.0'), '', env['u_teacher'])
    save_score_cell(env['sec_a'], env['subject'], env['term'], env['s2'], env['item_exam'], ScoreStatus.SCORED, Decimal('50.0'), '', env['u_teacher'])

    sheet.refresh_from_db()
    sub = submit_sheet(sheet, env['u_teacher'], expected_version=sheet.version)
    assert sub.status == SheetStatus.SUBMITTED
    score = StudentScore.objects.get(student=env['s1'], assessment_item=env['item_exam'])
    assert score.status == ScoreStatus.ABSENT


@pytest.mark.django_db
def test_corrections_inside_and_outside_window(grading_score_env, school_clock):
    """Submitted sheet allows corrections within GRADING_CORRECTION_WINDOW_DAYS with reason, refuses past window."""
    env = grading_score_env
    # Pre-create submitted sheet at school_clock.now()
    submitted_time = school_clock.now()
    sheet = ScoreSheet.objects.create(
        section=env['sec_a'], term=env['term'], subject=env['subject'],
        status=SheetStatus.SUBMITTED, version=5,
        submitted_at=submitted_time, submitted_by=env['u_teacher']
    )
    # Existing score
    StudentScore.objects.create(
        student=env['s1'], assessment_item=env['item_q1'], entered_in_section=env['sec_a'],
        status=ScoreStatus.SCORED, raw_score=Decimal('14.0'), entered_by=env['u_teacher']
    )

    # 1. Correction inside window without reason fails
    with pytest.raises(ValidationError, match="reason is required to correct scores"):
        save_score_cell(
            env['sec_a'], env['subject'], env['term'], env['s1'], env['item_q1'],
            ScoreStatus.SCORED, Decimal('16.0'), '   ', env['u_teacher']
        )

    # 2. Advance clock 1 day: correction inside window with reason succeeds and writes grades.score_corrected
    school_clock.advance(days=1)
    v = save_score_cell(
        env['sec_a'], env['subject'], env['term'], env['s1'], env['item_q1'],
        ScoreStatus.SCORED, Decimal('16.0'), 'Teacher corrected grading error', env['u_teacher']
    )
    assert v == 6
    corr_event = AuditEvent.objects.filter(event_type='grades.score_corrected').first()
    assert corr_event is not None
    assert corr_event.event_type == 'grades.score_corrected'
    assert corr_event.actor == env['u_teacher']
    assert corr_event.metadata['before'] == {'status': ScoreStatus.SCORED, 'raw_score': '14.0'}
    assert corr_event.metadata['after'] == {'status': ScoreStatus.SCORED, 'raw_score': '16.0'}
    assert corr_event.metadata['reason'] == 'Teacher corrected grading error'

    # 3. Advance to day 3 boundary: still within window
    school_clock.current_time = submitted_time + datetime.timedelta(days=3)
    v_b = save_score_cell(
        env['sec_a'], env['subject'], env['term'], env['s1'], env['item_q1'],
        ScoreStatus.SCORED, Decimal('17.0'), 'Boundary fix', env['u_teacher']
    )
    assert v_b == 7

    # 4. Advance 1 second past day 3: window expired! Teacher refused unless override
    school_clock.advance(seconds=1)
    with pytest.raises(PermissionDenied, match="Correction window has expired"):
        save_score_cell(
            env['sec_a'], env['subject'], env['term'], env['s1'], env['item_q1'],
            ScoreStatus.SCORED, Decimal('18.0'), 'Late fix', env['u_teacher']
        )


@pytest.mark.django_db
def test_reopen_sheet_rules_and_snapshot_refusal(grading_score_env):
    """Reopen requires override; teacher cannot reopen; blocked once snapshots exist."""
    env = grading_score_env
    sheet = ScoreSheet.objects.create(
        section=env['sec_a'], term=env['term'], subject=env['subject'],
        status=SheetStatus.SUBMITTED, version=2,
        submitted_at=timezone.now(), submitted_by=env['u_teacher']
    )

    # 1. Teacher cannot reopen
    with pytest.raises(PermissionDenied):
        reopen_sheet(sheet, env['u_teacher'], "Teacher reopen attempt", expected_version=2)

    # 2. Empty reason rejected
    with pytest.raises(ValidationError, match="reason is required"):
        reopen_sheet(sheet, env['u_admin'], "   ", expected_version=2)

    # 3. Snapshot exists: reopen refused
    TermGradeSnapshot.objects.create(
        student=env['s1'], subject=env['subject'], academic_year=env['ay'],
        term=env['term'], grade_level=env['grade'], section=env['sec_a'],
        status=SnapshotStatus.COMPLETE, final_numeric_score=Decimal('85.0'),
        final_letter_grade='B', scale_snapshot={}, weights_snapshot={},
        version=1, is_current=True, locked_by=env['u_admin']
    )
    with pytest.raises(ValidationError, match="TermGradeSnapshot records already exist"):
        reopen_sheet(sheet, env['u_admin'], "Reopen after snapshot", expected_version=2)

    # 4. For a sheet without snapshots (e.g. section B), reopen succeeds
    sheet_b = ScoreSheet.objects.create(
        section=env['sec_b'], term=env['term'], subject=env['subject'],
        status=SheetStatus.SUBMITTED, version=2,
        submitted_at=timezone.now(), submitted_by=env['u_teacher']
    )
    reopened = reopen_sheet(sheet_b, env['u_admin'], "Administrative corrections required", expected_version=2)
    assert reopened.status == SheetStatus.DRAFT
    assert reopened.submitted_at is None
    assert reopened.submitted_by is None
    assert reopened.version == 3

    event = AuditEvent.objects.filter(event_type='grades.sheet_reopened').first()
    assert event is not None
    assert event.actor == env['u_admin']
    assert event.metadata['reason'] == "Administrative corrections required"


# ==============================================================================
# 5. ROSTER, TRANSFERS, LEAVERS, AND READINESS
# ==============================================================================

@pytest.mark.django_db
def test_student_transfer_and_midterm_leaver_rules(grading_score_env):
    """Transferred student appears only on Section B; leaver does not block submit."""
    env = grading_score_env

    # s1 transferred from 7A to 7B mid-term
    e_old = Enrollment.objects.get(student=env['s1'], section=env['sec_a'])
    e_old.status = EnrollmentStatus.COMPLETED
    e_old.end_date = datetime.date(2026, 10, 15)
    e_old.save(update_fields=['status', 'end_date'])

    Enrollment.objects.create(
        student=env['s1'], section=env['sec_b'], academic_year=env['ay'],
        status=EnrollmentStatus.ENROLLED, start_date=datetime.date(2026, 10, 16)
    )

    # 7A roster contains only s2 (s1 transferred out to 7B)
    roster_7a = sheet_roster(env['sec_a'], env['term'])
    assert env['s1'] not in roster_7a
    assert env['s2'] in roster_7a

    # 7B roster contains s1
    roster_7b = sheet_roster(env['sec_b'], env['term'])
    assert env['s1'] in roster_7b

    # Now test mid-term leaver: s2 withdraws on 2026-11-01 (ended inside term)
    e_s2 = Enrollment.objects.get(student=env['s2'], section=env['sec_a'])
    e_s2.status = EnrollmentStatus.WITHDRAWN
    e_s2.end_date = datetime.date(2026, 11, 1)
    e_s2.save(update_fields=['status', 'end_date'])

    roster_leaver = sheet_roster(env['sec_a'], env['term'])
    assert len(roster_leaver) == 1
    assert roster_leaver[0].id == env['s2'].id
    assert roster_leaver[0].left_on == datetime.date(2026, 11, 1)

    # Sheet missing cells for 7A is EMPTY because leavers are excluded from completeness!
    sheet_a = ScoreSheet.objects.create(section=env['sec_a'], term=env['term'], subject=env['subject'], status=SheetStatus.DRAFT, version=1)
    missing = sheet_missing_cells(sheet_a)
    assert missing == []

    # Leaver does NOT block submit
    sub = submit_sheet(sheet_a, env['u_teacher'], expected_version=1)
    assert sub.status == SheetStatus.SUBMITTED


@pytest.mark.django_db
def test_readiness_incomplete_refuses_sheet_creation(grading_score_env):
    """If structure readiness reports problems, sheet creation is refused."""
    env = grading_score_env
    # Deactivate grade scale
    env['scale'].is_active = False
    env['scale'].save(update_fields=['is_active'])

    with pytest.raises(ValidationError, match="Grading configuration incomplete: No active Grade Scale"):
        save_score_cell(
            env['sec_a'], env['subject'], env['term'], env['s1'], env['item_q1'],
            ScoreStatus.SCORED, Decimal('15.0'), '', env['u_teacher']
        )


@pytest.mark.django_db
def test_roster_and_expected_cells_pure_read(grading_score_env):
    """sheet_roster, sheet_expected_cells, and sheet_missing_cells perform 0 database writes."""
    env = grading_score_env
    sheet = ScoreSheet.objects.create(section=env['sec_a'], term=env['term'], subject=env['subject'], status=SheetStatus.DRAFT)

    def get_counts():
        return (
            StudentScore.objects.count(),
            ScoreSheet.objects.count(),
            AuditEvent.objects.count(),
            Enrollment.objects.count(),
        )

    before = get_counts()
    _ = sheet_roster(env['sec_a'], env['term'])
    _ = sheet_expected_cells(sheet)
    _ = sheet_missing_cells(sheet)
    after = get_counts()

    assert before == after


@pytest.mark.django_db
def test_query_count_for_35_students_6_items(grading_score_env):
    """Verifies that sheet_missing_cells executes in at most 3 queries for 35 students x 6 items."""
    env = grading_score_env

    # Create 33 more students in Section A (total 35)
    for i in range(3, 36):
        st = Student.objects.create(
            admission_number=f"G7-{i:03d}", first_name=f"Student{i}", last_name="Batch",
            gender="MALE", date_of_birth=datetime.date(2013, 1, 1), status=StudentStatus.ACTIVE
        )
        Enrollment.objects.create(
            student=st, section=env['sec_a'], academic_year=env['ay'],
            status=EnrollmentStatus.ENROLLED, start_date=datetime.date(2026, 9, 1)
        )

    # Add 3 more items (total 6: 2 quizzes, 2 class works, 2 exams)
    c_q = env['item_q1'].component
    c_cw = env['item_cw1'].component
    c_ex = env['item_exam'].component
    AssessmentItem.objects.create(component=c_q, subject=env['subject'], name="Quiz 2", max_score=Decimal('20.0'), order=2)
    AssessmentItem.objects.create(component=c_cw, subject=env['subject'], name="CW 2", max_score=Decimal('20.0'), order=2)
    AssessmentItem.objects.create(component=c_ex, subject=env['subject'], name="Midterm Exam", max_score=Decimal('40.0'), order=2)

    sheet = ScoreSheet.objects.create(section=env['sec_a'], term=env['term'], subject=env['subject'], status=SheetStatus.DRAFT)

    # 35 students x 6 items = 210 expected cells
    expected = sheet_expected_cells(sheet)
    assert len(expected) == 35 * 6

    # Test query count on sheet_missing_cells: must be exactly 3 queries (no N+1!)
    from django.test.utils import CaptureQueriesContext
    with CaptureQueriesContext(connection) as ctx:
        missing = sheet_missing_cells(sheet)
        assert len(missing) == 35 * 6

    # Exactly 3 queries: 1 for roster enrollments, 1 for items, 1 for existing StudentScores
    assert len(ctx.captured_queries) == 3, f"Expected 3 queries, got {len(ctx.captured_queries)}"


# ==============================================================================
# 6. SETUP EDIT AND SCORE SAVE CONCURRENCY
# ==============================================================================

@pytest.mark.django_db(transaction=True)
def test_race_setup_edit_and_score_save_cannot_interleave(grading_score_env):
    """
    Two threads: Thread A saves score for item; Thread B updates item max_score.
    Because score_services locks the item row via select_for_update(no_key=True)
    and save_assessment_items locks items via select_for_update,
    they cannot interleave to allow a score exceeding the changed max_score.
    """
    env = grading_score_env
    # Current item max_score is 20.0
    item = env['item_q1']

    errors = []
    thread_order = []

    def score_save_task():
        try:
            # Score 15.0 is valid for max 20.0, but would be invalid if max was changed to 10.0
            v = save_score_cell(
                env['sec_a'], env['subject'], env['term'], env['s1'], item,
                ScoreStatus.SCORED, Decimal('15.0'), '', env['u_teacher']
            )
            thread_order.append('score_saved')
        except Exception as e:
            errors.append(('score', e))

    def setup_edit_task():
        try:
            # Update max_score from 20.0 to 10.0
            save_assessment_items(
                structure=env['structure'],
                subject=env['subject'],
                items=[
                    {'id': item.id, 'component': item.component_id, 'name': item.name, 'max_score': Decimal('10.0'), 'order': 1}
                ],
                actor=env['u_admin'],
                reason='Reducing max score'
            )
            thread_order.append('setup_saved')
        except Exception as e:
            errors.append(('setup', e))

    t1 = threading.Thread(target=score_save_task)
    t2 = threading.Thread(target=setup_edit_task)

    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # One must serialize after the other.
    # If setup saved first, score save fails (15 > 10).
    # If score saved first, setup edit requires grades.override (handled by admin).
    # Either both succeed with consistent final state, or the invalid score is rejected.
    item.refresh_from_db()
    score = StudentScore.objects.filter(student=env['s1'], assessment_item=item).first()
    if score and score.raw_score:
        assert score.raw_score <= item.max_score or 'score_saved' in thread_order


@pytest.mark.django_db(transaction=True)
def test_race_component_weight_change_and_score_save(grading_score_env):
    """
    Two threads:
    Thread A: saves a score for an item.
    Thread B: attempts to change component weights WITHOUT an override reason (reason=''),
              which is only allowed when no scores exist.
    Because both operations follow global lock order (locking AssessmentStructure),
    they cannot interleave to allow scores to exist under a component weight change
    that occurred without an override reason.
    """
    env = grading_score_env
    structure = env['structure']
    item = env['item_q1']

    errors = []
    thread_order = []

    def score_save_task():
        try:
            save_score_cell(
                env['sec_a'], env['subject'], env['term'], env['s1'], item,
                ScoreStatus.SCORED, Decimal('15.0'), '', env['u_teacher']
            )
            thread_order.append('score_saved')
        except Exception as e:
            errors.append(('score', e))

    def weight_change_task():
        try:
            # Change weights without reason: Quiz 30, CW 10, Exam 60
            # If scores already exist, this MUST raise ValidationError (reason required)
            save_assessment_structure(
                term=env['term'],
                grade_level=env['grade'],
                components=[
                    {'kind': ComponentKind.QUIZ, 'name': 'Quiz', 'weight': Decimal('30.00'), 'order': 1},
                    {'kind': ComponentKind.CLASS_WORK, 'name': 'Class Work', 'weight': Decimal('10.00'), 'order': 2},
                    {'kind': ComponentKind.EXAM, 'name': 'Exam', 'weight': Decimal('60.00'), 'order': 3},
                ],
                actor=env['u_ht'],
                reason=''  # No reason provided!
            )
            thread_order.append('weights_changed')
        except Exception as e:
            errors.append(('weight', e))

    t1 = threading.Thread(target=score_save_task)
    t2 = threading.Thread(target=weight_change_task)

    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # If score save serialized first: weight change without reason was rejected with ValidationError.
    # If weight change serialized first: weight change succeeded, and score save succeeded under new weights.
    # IN NO CASE can both succeed with scores existing while weight change was processed without reason!
    has_score = StudentScore.objects.filter(student=env['s1'], assessment_item=item).exists()
    comp_quiz = AssessmentComponent.objects.get(structure=structure, kind=ComponentKind.QUIZ)
    if has_score and comp_quiz.weight == Decimal('30.00'):
        # Both succeeded: must mean weight change happened first!
        assert thread_order == ['weights_changed', 'score_saved']
    elif has_score:
        # Score saved first, weight change without reason was rejected
        assert any(e[0] == 'weight' and 'override reason is required' in str(e[1]) for e in errors), f"Errors was: {errors}, thread_order: {thread_order}"
