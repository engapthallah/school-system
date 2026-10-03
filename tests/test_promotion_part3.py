import pytest
from datetime import date
from unittest.mock import patch
from django.db import transaction
from django.core.exceptions import ValidationError
from django.utils import timezone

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
    bulk_change_student_status, ALLOWED_STATUS_TRANSITIONS, ROLLBACK_STATUS_TRANSITIONS
)


@pytest.fixture
def execution_setup(db):
    """Sets up a complete academic structure for execution testing."""
    admin_user = User.objects.create_user(phone_number="+252615222222", password="password123")
    admin_role = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})[0]
    admin_user.roles.add(admin_role)

    y1 = AcademicYear.objects.create(name="2024-2025", start_date=date(2024, 9, 1), end_date=date(2025, 6, 30), is_current=True)
    y2 = AcademicYear.objects.create(name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 6, 30), is_current=False)

    g_kg1 = GradeLevel.objects.create(name="KG1", short_code="KG1", order=1)
    g_g1 = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=2)
    g_g8 = GradeLevel.objects.create(name="Grade 8", short_code="G8", order=3, is_final_level=True)

    sec_kg1_y1 = Section.objects.create(name="A", grade_level=g_kg1, academic_year=y1, capacity=35)
    sec_g1_y1 = Section.objects.create(name="A", grade_level=g_g1, academic_year=y1, capacity=35)
    sec_g8_y1 = Section.objects.create(name="A", grade_level=g_g8, academic_year=y1, capacity=35)

    sec_kg1_y2 = Section.objects.create(name="A", grade_level=g_kg1, academic_year=y2, capacity=35)
    sec_g1_y2 = Section.objects.create(name="A", grade_level=g_g1, academic_year=y2, capacity=35)
    sec_g8_y2 = Section.objects.create(name="A", grade_level=g_g8, academic_year=y2, capacity=35)

    # Student 1: PROMOTE (KG1 -> Grade 1)
    s_promote = Student.objects.create(
        admission_number="ADM-P-01", first_name="Ayaan", last_name="Farah",
        gender="FEMALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    en_promote = Enrollment.objects.create(
        student=s_promote, academic_year=y1, section=sec_kg1_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    # Student 2: REPEAT (stays in KG1)
    s_repeat = Student.objects.create(
        admission_number="ADM-R-01", first_name="Bashiir", last_name="Hassan",
        gender="MALE", date_of_birth=date(2018, 2, 1), status=StudentStatus.ACTIVE
    )
    en_repeat = Enrollment.objects.create(
        student=s_repeat, academic_year=y1, section=sec_kg1_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    # Student 3: GRADUATE (Grade 8 -> Graduated)
    s_grad = Student.objects.create(
        admission_number="ADM-G-01", first_name="Cali", last_name="Warsame",
        gender="MALE", date_of_birth=date(2010, 3, 1), status=StudentStatus.ACTIVE
    )
    en_grad = Enrollment.objects.create(
        student=s_grad, academic_year=y1, section=sec_g8_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    # Student 4: WITHDRAW (KG1 -> Withdrawn)
    s_with = Student.objects.create(
        admission_number="ADM-W-01", first_name="Deeqa", last_name="Nuux",
        gender="FEMALE", date_of_birth=date(2018, 4, 1), status=StudentStatus.ACTIVE
    )
    en_with = Enrollment.objects.create(
        student=s_with, academic_year=y1, section=sec_kg1_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    return {
        'admin': admin_user,
        'y1': y1,
        'y2': y2,
        'sec_kg1_y1': sec_kg1_y1,
        'sec_g1_y1': sec_g1_y1,
        'sec_g8_y1': sec_g8_y1,
        'sec_kg1_y2': sec_kg1_y2,
        'sec_g1_y2': sec_g1_y2,
        'sec_g8_y2': sec_g8_y2,
        's_promote': s_promote,
        'en_promote': en_promote,
        's_repeat': s_repeat,
        'en_repeat': en_repeat,
        's_grad': s_grad,
        'en_grad': en_grad,
        's_with': s_with,
        'en_with': en_with,
    }


@pytest.mark.django_db
def test_execute_promotion_full_flow(execution_setup):
    """Verify execute_promotion correctly handles all outcomes, simple_history, StudentStatusChange, and run records."""
    data = execution_setup
    admin = data['admin']
    y1 = data['y1']
    y2 = data['y2']

    draft = create_promotion_draft(y1, y2, admin)

    # Student 2 override to REPEAT into sec_kg1_y2
    update_draft_item(
        draft, data['s_repeat'], PromotionOutcome.REPEAT,
        target_section=data['sec_kg1_y2'], actor=admin
    )

    # Student 4 override to WITHDRAW with reason
    update_draft_item(
        draft, data['s_with'], PromotionOutcome.WITHDRAW,
        reason="Moving abroad", actor=admin
    )

    run = execute_promotion(draft.id, admin)

    assert run.status == PromotionRunStatus.COMPLETED
    assert run.is_rolled_back is False
    assert run.promoted_count == 1
    assert run.repeated_count == 1
    assert run.graduated_count == 1
    assert run.withdrawn_count == 1

    # Verify source enrollments closed
    en_p = Enrollment.objects.get(id=data['en_promote'].id)
    assert en_p.status == EnrollmentStatus.COMPLETED
    assert en_p.end_date is not None

    en_r = Enrollment.objects.get(id=data['en_repeat'].id)
    assert en_r.status == EnrollmentStatus.REPEATED

    en_g = Enrollment.objects.get(id=data['en_grad'].id)
    assert en_g.status == EnrollmentStatus.COMPLETED

    en_w = Enrollment.objects.get(id=data['en_with'].id)
    assert en_w.status == EnrollmentStatus.WITHDRAWN

    # Verify target enrollments created for PROMOTE and REPEAT
    t_en_p = Enrollment.objects.filter(student=data['s_promote'], academic_year=y2).first()
    assert t_en_p is not None
    assert t_en_p.status == EnrollmentStatus.ENROLLED
    assert t_en_p.section == data['sec_g1_y2']
    assert t_en_p.start_date == y2.start_date

    t_en_r = Enrollment.objects.filter(student=data['s_repeat'], academic_year=y2).first()
    assert t_en_r is not None
    assert t_en_r.status == EnrollmentStatus.ENROLLED
    assert t_en_r.section == data['sec_kg1_y2']

    # No target enrollments for GRADUATE and WITHDRAW
    assert not Enrollment.objects.filter(student=data['s_grad'], academic_year=y2).exists()
    assert not Enrollment.objects.filter(student=data['s_with'], academic_year=y2).exists()

    # Verify student status changes
    s_grad_db = Student.objects.get(id=data['s_grad'].id)
    assert s_grad_db.status == StudentStatus.GRADUATED

    s_with_db = Student.objects.get(id=data['s_with'].id)
    assert s_with_db.status == StudentStatus.WITHDRAWN

    # StudentStatusChange rows
    sc_grad = StudentStatusChange.objects.filter(student=data['s_grad']).first()
    assert sc_grad is not None
    assert sc_grad.old_status == StudentStatus.ACTIVE
    assert sc_grad.new_status == StudentStatus.GRADUATED
    assert sc_grad.actor == admin

    sc_with = StudentStatusChange.objects.filter(student=data['s_with']).first()
    assert sc_with is not None
    assert sc_with.new_status == StudentStatus.WITHDRAWN

    # Verify PromotionRunItem rows
    items = list(PromotionRunItem.objects.filter(run=run))
    assert len(items) == 4
    run_item_map = {item.student_id: item for item in items}

    assert run_item_map[data['s_promote'].id].outcome == PromotionOutcome.PROMOTE
    assert run_item_map[data['s_promote'].id].target_enrollment == t_en_p

    assert run_item_map[data['s_grad'].id].outcome == PromotionOutcome.GRADUATE
    assert run_item_map[data['s_grad'].id].status_change == sc_grad

    # Draft marked EXECUTED
    draft.refresh_from_db()
    assert draft.status == PromotionDraftStatus.EXECUTED
    assert draft.executed_run == run

    # Target year is NOT made current automatically (Section 2.5)
    y2.refresh_from_db()
    assert y2.is_current is False

    # Historical records exist in simple_history
    assert en_p.history.count() >= 2
    assert t_en_p.history.count() >= 1
    assert s_grad_db.history.count() >= 2


@pytest.mark.django_db
def test_execute_promotion_idempotency_and_stale_fingerprint(execution_setup):
    """Verify second execution refuses (idempotency) and stale preview is refused if DB state changed."""
    data = execution_setup
    admin = data['admin']
    y1 = data['y1']
    y2 = data['y2']

    draft = create_promotion_draft(y1, y2, admin)

    # 1. Modify student status after draft creation -> world fingerprint changes
    s = data['s_promote']
    s.status = StudentStatus.SUSPENDED
    s.save()

    with pytest.raises(ValidationError) as exc:
        execute_promotion(draft.id, admin)
    assert "data changed" in str(exc.value).lower()

    # Restore student and refresh draft
    s.status = StudentStatus.ACTIVE
    s.save()
    draft.world_fingerprint = ""  # Force mismatch until refreshed
    draft.save()

    with pytest.raises(ValidationError):
        execute_promotion(draft.id, admin)

    # Recompute draft fingerprint to match
    from apps.students.services import compute_world_fingerprint
    draft.world_fingerprint = compute_world_fingerprint(y1, y2)
    draft.save()

    # Now execute succeeds
    run = execute_promotion(draft.id, admin)
    assert run.status == PromotionRunStatus.COMPLETED

    # 2. Second execution refuses immediately (idempotency guard)
    with pytest.raises(ValidationError) as exc2:
        execute_promotion(draft.id, admin)
    assert "already been executed" in str(exc2.value)


@pytest.mark.django_db
def test_execute_promotion_atomicity_on_failure(execution_setup):
    """Verify that any exception halfway through execution rolls back everything completely."""
    data = execution_setup
    admin = data['admin']
    y1 = data['y1']
    y2 = data['y2']

    draft = create_promotion_draft(y1, y2, admin)

    # Patch PromotionRun.objects.create to raise an unexpected database error
    with patch('apps.students.models.PromotionRun.objects.create', side_effect=RuntimeError("Simulated DB Crash")):
        with pytest.raises(RuntimeError):
            execute_promotion(draft.id, admin)

    # Verify NOTHING was committed: draft is still OPEN, no new enrollments, no status changes
    draft.refresh_from_db()
    assert draft.status == PromotionDraftStatus.OPEN
    assert draft.executed_run is None

    en_p = Enrollment.objects.get(id=data['en_promote'].id)
    assert en_p.status == EnrollmentStatus.ENROLLED  # Not closed!

    assert not Enrollment.objects.filter(academic_year=y2).exists()
    assert not PromotionRun.objects.filter(source_year=y1, target_year=y2).exists()
    assert not PromotionRunItem.objects.exists()


@pytest.mark.django_db
def test_rollback_status_transition_family(execution_setup):
    """Verify dedicated ROLLBACK status transition family allows GRADUATED/WITHDRAWN -> ACTIVE, but NORMAL forbids it."""
    data = execution_setup
    admin = data['admin']
    student = data['s_grad']
    student.status = StudentStatus.GRADUATED
    student.save()

    # Normal transition map forbids GRADUATED -> ACTIVE
    with pytest.raises(ValidationError) as exc:
        bulk_change_student_status(
            [student], StudentStatus.ACTIVE, reason="Attempted normal un-graduate",
            actor=admin, transition_family="NORMAL"
        )
    assert "Invalid NORMAL status transition" in str(exc.value)

    # Dedicated ROLLBACK family permits GRADUATED -> ACTIVE
    res = bulk_change_student_status(
        [student], StudentStatus.ACTIVE, reason="Promotion Rollback",
        actor=admin, transition_family="ROLLBACK"
    )
    student.refresh_from_db()
    assert student.status == StudentStatus.ACTIVE
    assert student.id in res
    assert res[student.id].new_status == StudentStatus.ACTIVE
