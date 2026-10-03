import pytest
from datetime import date
from django.db import transaction
from django.core.exceptions import ValidationError

from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.core.models import AuditEvent
from apps.students.models import (
    Student, Enrollment, EnrollmentStatus, StudentStatus, StudentStatusChange,
    PromotionDraft, PromotionDraftStatus, PromotionDraftItem,
    PromotionOutcome, PromotionDraftItemFlag, PromotionRun,
    PromotionRunStatus, PromotionRunItem
)
from apps.students.services import (
    create_promotion_draft, update_draft_item, execute_promotion,
    rollback_promotion, register_rollback_blocker, check_can_rollback_run,
    _ROLLBACK_BLOCKERS
)


@pytest.fixture
def rollback_setup(db):
    """Sets up a complete academic structure and executes a promotion run ready for rollback testing."""
    admin_user = User.objects.create_user(phone_number="+252615333333", password="password123")
    admin_role = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})[0]
    admin_user.roles.add(admin_role)

    teacher_user = User.objects.create_user(phone_number="+252615333334", password="password123")
    teacher_role = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})[0]
    teacher_user.roles.add(teacher_role)

    y1 = AcademicYear.objects.create(name="2024-2025", start_date=date(2024, 9, 1), end_date=date(2025, 6, 30))
    y2 = AcademicYear.objects.create(name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 6, 30))

    g_kg1 = GradeLevel.objects.create(name="KG1", short_code="KG1", order=1)
    g_g1 = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=2)
    g_g8 = GradeLevel.objects.create(name="Grade 8", short_code="G8", order=3, is_final_level=True)

    sec_kg1_y1 = Section.objects.create(name="A", grade_level=g_kg1, academic_year=y1, capacity=35)
    sec_g1_y1 = Section.objects.create(name="A", grade_level=g_g1, academic_year=y1, capacity=35)
    sec_g8_y1 = Section.objects.create(name="A", grade_level=g_g8, academic_year=y1, capacity=35)

    sec_kg1_y2 = Section.objects.create(name="A", grade_level=g_kg1, academic_year=y2, capacity=35)
    sec_g1_y2 = Section.objects.create(name="A", grade_level=g_g1, academic_year=y2, capacity=35)
    sec_g8_y2 = Section.objects.create(name="A", grade_level=g_g8, academic_year=y2, capacity=35)

    # Student 1: PROMOTE
    s1 = Student.objects.create(
        admission_number="ADM-RB-01", first_name="Aamina", last_name="Warsame",
        gender="FEMALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    en1 = Enrollment.objects.create(
        student=s1, academic_year=y1, section=sec_kg1_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    # Student 2: GRADUATE
    s2 = Student.objects.create(
        admission_number="ADM-RB-02", first_name="Bilaal", last_name="Jama",
        gender="MALE", date_of_birth=date(2010, 2, 1), status=StudentStatus.ACTIVE
    )
    en2 = Enrollment.objects.create(
        student=s2, academic_year=y1, section=sec_g8_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    draft = create_promotion_draft(y1, y2, admin_user)
    run = execute_promotion(draft.id, admin_user)

    return {
        'admin': admin_user,
        'teacher': teacher_user,
        'y1': y1,
        'y2': y2,
        'draft': draft,
        'run': run,
        's1': s1,
        's2': s2,
        'en1': en1,
        'en2': en2,
    }


@pytest.mark.django_db
def test_rollback_admin_only_and_reason_required(rollback_setup):
    """Verify rollback requires Admin role and a non-empty reason."""
    data = rollback_setup
    run = data['run']
    teacher = data['teacher']
    admin = data['admin']

    # Non-admin rejected
    with pytest.raises(ValidationError) as exc:
        rollback_promotion(run, teacher, reason="Mistake")
    assert "Only an Admin" in str(exc.value)

    # Empty reason rejected
    with pytest.raises(ValidationError) as exc2:
        rollback_promotion(run, admin, reason="   ")
    assert "reason is required" in str(exc2.value)


@pytest.mark.django_db
def test_rollback_only_most_recent_run(rollback_setup):
    """Verify only the most recent non-rolled-back run can be rolled back."""
    data = rollback_setup
    admin = data['admin']
    y2 = data['y2']
    run1 = data['run']

    # Create a third academic year y3 and promote a student from y2 to y3
    y3 = AcademicYear.objects.create(name="2026-2027", start_date=date(2026, 9, 1), end_date=date(2027, 6, 30))
    g1 = GradeLevel.objects.get(short_code="G1")
    g8 = GradeLevel.objects.get(short_code="G8")
    sec_g1_y3 = Section.objects.create(name="A", grade_level=g1, academic_year=y3, capacity=35)
    sec_g8_y3 = Section.objects.create(name="A", grade_level=g8, academic_year=y3, capacity=35)

    # S1 is currently in y2 Grade 1
    draft2 = create_promotion_draft(y2, y3, admin)
    run2 = execute_promotion(draft2.id, admin)

    # Attempting to rollback older run1 fails
    with pytest.raises(ValidationError) as exc:
        rollback_promotion(run1, admin, reason="Rollback older run")
    assert "most recent active promotion run" in str(exc.value)

    # Rolling back run2 succeeds
    rollback_promotion(run2, admin, reason="Rollback run 2")

    # Now run1 is the most recent active run again, so it can be rolled back!
    rollback_promotion(run1, admin, reason="Rollback run 1 now allowed")
    run1.refresh_from_db()
    assert run1.status == PromotionRunStatus.ROLLED_BACK


@pytest.mark.django_db
def test_rollback_registered_blockers(rollback_setup):
    """Verify rollback is refused when a registered blocker reports dependent records."""
    data = rollback_setup
    admin = data['admin']
    run = data['run']

    def sample_blocker(promo_run):
        return True, ["Attendance records exist for the target academic year."]

    _ROLLBACK_BLOCKERS.clear()
    register_rollback_blocker(sample_blocker)

    try:
        with pytest.raises(ValidationError) as exc:
            rollback_promotion(run, admin, reason="Rollback test with blocker")
        assert "Attendance records exist" in str(exc.value)
    finally:
        _ROLLBACK_BLOCKERS.clear()


@pytest.mark.django_db
def test_rollback_conflict_checks_detect_mutations(rollback_setup):
    """Verify rollback detects if student state or target enrollment changed after the run."""
    data = rollback_setup
    admin = data['admin']
    run = data['run']
    s1 = data['s1']

    # Target enrollment for s1 was marked CANCELLED or COMPLETED manually
    t_en = Enrollment.objects.get(student=s1, academic_year=data['y2'])
    t_en.status = EnrollmentStatus.COMPLETED
    t_en.save()

    with pytest.raises(ValidationError) as exc:
        rollback_promotion(run, admin, reason="Test conflict check")
    assert "Target enrollment status is now 'Completed'" in str(exc.value)

    # Restore target enrollment
    t_en.status = EnrollmentStatus.ENROLLED
    t_en.save()

    # Now change student status
    s1.status = StudentStatus.SUSPENDED
    s1.save()

    with pytest.raises(ValidationError) as exc2:
        rollback_promotion(run, admin, reason="Test student status conflict")
    assert "Status changed from 'ACTIVE' to 'SUSPENDED'" in str(exc2.value)


@pytest.mark.django_db
def test_rollback_success_full_restoration_and_repromotion(rollback_setup):
    """Verify successful rollback restores source enrollments, cancels target enrollments, restores status, and allows re-promotion."""
    data = rollback_setup
    admin = data['admin']
    run = data['run']
    y1 = data['y1']
    y2 = data['y2']
    s1 = data['s1']
    s2 = data['s2']
    en1 = data['en1']

    # S2 was graduated by the promotion
    s2.refresh_from_db()
    assert s2.status == StudentStatus.GRADUATED

    run = rollback_promotion(run, admin, reason="Administrative correction")

    assert run.status == PromotionRunStatus.ROLLED_BACK
    assert run.is_rolled_back is True
    assert run.rolled_back_by == admin
    assert run.rolled_back_at is not None
    assert run.rollback_reason == "Administrative correction"

    # Source enrollment en1 restored to ENROLLED and end_date None
    en1.refresh_from_db()
    assert en1.status == EnrollmentStatus.ENROLLED
    assert en1.end_date is None

    # Target enrollment for s1 is now CANCELLED
    t_en = Enrollment.objects.get(student=s1, academic_year=y2)
    assert t_en.status == EnrollmentStatus.CANCELLED

    # Graduated student s2 restored to ACTIVE via dedicated ROLLBACK transition
    s2.refresh_from_db()
    assert s2.status == StudentStatus.ACTIVE

    # Status change record exists
    sc = StudentStatusChange.objects.filter(student=s2, old_status=StudentStatus.GRADUATED, new_status=StudentStatus.ACTIVE).first()
    assert sc is not None
    assert sc.actor == admin

    # Draft remains EXECUTED
    data['draft'].refresh_from_db()
    assert data['draft'].status == PromotionDraftStatus.EXECUTED

    # AuditEvent written
    audit = AuditEvent.objects.filter(event_type='PROMOTION_ROLLED_BACK', object_id=str(run.id)).first()
    assert audit is not None
    assert audit.actor == admin

    # 5.6: The same year pair can be promoted again!
    new_draft = create_promotion_draft(y1, y2, admin)
    assert new_draft.status == PromotionDraftStatus.OPEN
    assert new_draft.id != data['draft'].id
    assert new_draft.items.count() == 2
