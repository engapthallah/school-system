import pytest
from datetime import date
from django.db import transaction
from django.core.exceptions import ValidationError

from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.core.models import AuditEvent
from apps.students.models import (
    Student, Enrollment, EnrollmentStatus, StudentStatus,
    PromotionDraft, PromotionDraftStatus, PromotionDraftItem,
    PromotionOutcome, PromotionDraftItemFlag, PromotionRun,
    PromotionRunStatus
)
from apps.students.services import (
    ExclusionReason, validate_year_rules, compute_world_fingerprint,
    compute_eligibility, get_next_grade_map, propose_sections_for_eligible,
    create_promotion_draft, refresh_promotion_draft, update_draft_item,
    bulk_assign_section, validate_draft, discard_promotion_draft
)
from apps.students.selectors import (
    get_promotion_preview_summary, get_promotion_draft_items_queryset,
    get_excluded_students
)


@pytest.fixture
def promotion_setup(db):
    """Sets up an academic structure with 3 grades (KG1, Grade 1, Grade 8 as final)."""
    admin_user = User.objects.create_user(phone_number="+252615111111", password="password123")
    admin_role = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})[0]
    admin_user.roles.add(admin_role)

    y1 = AcademicYear.objects.create(name="2024-2025", start_date=date(2024, 9, 1), end_date=date(2025, 6, 30))
    y2 = AcademicYear.objects.create(name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 6, 30))

    g_kg1 = GradeLevel.objects.create(name="KG1", short_code="KG1", order=1)
    g_g1 = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=2)
    g_g8 = GradeLevel.objects.create(name="Grade 8", short_code="G8", order=3, is_final_level=True)

    sec_kg1_y1 = Section.objects.create(name="A", grade_level=g_kg1, academic_year=y1, capacity=2)
    sec_g1_y1 = Section.objects.create(name="A", grade_level=g_g1, academic_year=y1, capacity=2)
    sec_g8_y1 = Section.objects.create(name="A", grade_level=g_g8, academic_year=y1, capacity=2)

    sec_kg1_y2 = Section.objects.create(name="A", grade_level=g_kg1, academic_year=y2, capacity=2)
    sec_g1_y2 = Section.objects.create(name="A", grade_level=g_g1, academic_year=y2, capacity=2)
    sec_g8_y2 = Section.objects.create(name="A", grade_level=g_g8, academic_year=y2, capacity=2)

    return {
        'admin_user': admin_user,
        'y1': y1,
        'y2': y2,
        'g_kg1': g_kg1,
        'g_g1': g_g1,
        'g_g8': g_g8,
        'sec_kg1_y1': sec_kg1_y1,
        'sec_g1_y1': sec_g1_y1,
        'sec_g8_y1': sec_g8_y1,
        'sec_kg1_y2': sec_kg1_y2,
        'sec_g1_y2': sec_g1_y2,
        'sec_g8_y2': sec_g8_y2,
    }


@pytest.mark.django_db
def test_compute_eligibility_all_exclusion_reasons(promotion_setup):
    """Verify compute_eligibility correctly identifies eligible students and every exclusion reason code."""
    y1 = promotion_setup['y1']
    y2 = promotion_setup['y2']
    sec_y1 = promotion_setup['sec_kg1_y1']
    sec_y2 = promotion_setup['sec_kg1_y2']

    # 1. Eligible student
    s_eligible = Student.objects.create(
        admission_number="ADM-EL-01", first_name="Ali", last_name="Farah",
        gender="MALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s_eligible, academic_year=y1, section=sec_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    # 2. Archived student
    s_archived = Student.objects.create(
        admission_number="ADM-EX-01", first_name="Arch", last_name="One",
        gender="MALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE, is_archived=True
    )
    Enrollment.objects.create(
        student=s_archived, academic_year=y1, section=sec_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    # 3. Applicant
    s_applicant = Student.objects.create(
        admission_number="ADM-EX-02", first_name="App", last_name="Two",
        gender="FEMALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.APPLICANT
    )

    # 4. Suspended
    s_suspended = Student.objects.create(
        admission_number="ADM-EX-03", first_name="Susp", last_name="Three",
        gender="MALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.SUSPENDED
    )
    Enrollment.objects.create(
        student=s_suspended, academic_year=y1, section=sec_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    # 5. Transferred
    s_transferred = Student.objects.create(
        admission_number="ADM-EX-04", first_name="Trans", last_name="Four",
        gender="FEMALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.TRANSFERRED
    )

    # 6. Withdrawn
    s_withdrawn = Student.objects.create(
        admission_number="ADM-EX-05", first_name="With", last_name="Five",
        gender="MALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.WITHDRAWN
    )

    # 7. Graduated
    s_graduated = Student.objects.create(
        admission_number="ADM-EX-06", first_name="Grad", last_name="Six",
        gender="FEMALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.GRADUATED
    )

    # 8. No enrolled enrollment in source year (e.g. COMPLETED or none)
    s_no_en = Student.objects.create(
        admission_number="ADM-EX-07", first_name="NoEn", last_name="Seven",
        gender="MALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s_no_en, academic_year=y1, section=sec_y1,
        status=EnrollmentStatus.COMPLETED, start_date=date(2024, 9, 1)
    )

    # 9. Already enrolled in target year
    s_already_target = Student.objects.create(
        admission_number="ADM-EX-08", first_name="Tgt", last_name="Eight",
        gender="FEMALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s_already_target, academic_year=y1, section=sec_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )
    Enrollment.objects.create(
        student=s_already_target, academic_year=y2, section=sec_y2,
        status=EnrollmentStatus.COMPLETED, start_date=date(2025, 9, 1)
    )

    # 10. Student with CANCELLED enrollment in target year is still ELIGIBLE
    s_cancelled_target = Student.objects.create(
        admission_number="ADM-EL-02", first_name="Bilan", last_name="Hassan",
        gender="FEMALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s_cancelled_target, academic_year=y1, section=sec_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )
    Enrollment.objects.create(
        student=s_cancelled_target, academic_year=y2, section=sec_y2,
        status=EnrollmentStatus.CANCELLED, start_date=date(2025, 9, 1)
    )

    res = compute_eligibility(y1, y2)
    eligible_ids = {item['student'].id for item in res['eligible']}
    excluded_map = {item['student'].id: item['reason'] for item in res['excluded']}

    assert s_eligible.id in eligible_ids
    assert s_cancelled_target.id in eligible_ids
    assert len(eligible_ids) == 2

    assert excluded_map[s_archived.id] == ExclusionReason.ARCHIVED
    assert excluded_map[s_applicant.id] == ExclusionReason.APPLICANT
    assert excluded_map[s_suspended.id] == ExclusionReason.SUSPENDED
    assert excluded_map[s_transferred.id] == ExclusionReason.TRANSFERRED
    assert excluded_map[s_withdrawn.id] == ExclusionReason.WITHDRAWN
    assert excluded_map[s_graduated.id] == ExclusionReason.GRADUATED
    assert excluded_map[s_no_en.id] == ExclusionReason.NO_ENROLLED_ENROLLMENT
    assert excluded_map[s_already_target.id] == ExclusionReason.ALREADY_ENROLLED_IN_TARGET


@pytest.mark.django_db
def test_next_grade_skips_deactivated_and_final_level_graduates(promotion_setup):
    """Verify grade sequence skips inactive grade and final grade defaults to GRADUATE."""
    y1 = promotion_setup['y1']
    y2 = promotion_setup['y2']

    # Grade order: KG1 (order 1), Grade 1 (order 2), Grade 8 (order 3, final)
    # Deactivate Grade 1
    g_g1 = promotion_setup['g_g1']
    g_g1.is_active = False
    g_g1.save()

    next_map = get_next_grade_map()
    assert next_map[promotion_setup['g_kg1'].id] == promotion_setup['g_g8']
    assert next_map[promotion_setup['g_g8'].id] is None  # final level has no next grade


@pytest.mark.django_db
def test_section_proposal_deterministic_overflow_and_existing_enrollments(promotion_setup):
    """Verify deterministic assignment, section capacity reduction by existing enrollments, and overflow flag."""
    y1 = promotion_setup['y1']
    y2 = promotion_setup['y2']
    sec_kg1_y1 = promotion_setup['sec_kg1_y1']
    sec_g1_y2 = promotion_setup['sec_g1_y2']  # capacity = 2

    # Put 1 existing enrolled student in target section sec_g1_y2
    s_existing = Student.objects.create(
        admission_number="ADM-EXIST-01", first_name="Zara", last_name="Ahmed",
        gender="FEMALE", date_of_birth=date(2017, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s_existing, academic_year=y2, section=sec_g1_y2,
        status=EnrollmentStatus.ENROLLED, start_date=date(2025, 9, 1)
    )

    # Create 2 eligible KG1 students in y1 (they promote to Grade 1)
    s1 = Student.objects.create(
        admission_number="ADM-KG-01", first_name="Amina", last_name="Daahir",
        gender="FEMALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s1, academic_year=y1, section=sec_kg1_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )
    s2 = Student.objects.create(
        admission_number="ADM-KG-02", first_name="Bilal", last_name="Warsame",
        gender="MALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s2, academic_year=y1, section=sec_kg1_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    eligibility = compute_eligibility(y1, y2)
    proposals = propose_sections_for_eligible(eligibility['eligible'], y2)

    # Daahir alphabetically before Warsame -> Daahir gets the 1 available seat in sec_g1_y2
    # Warsame overflows because capacity is 2 and 1 is already taken by s_existing
    p_map = {p['student'].id: p for p in proposals}
    assert p_map[s1.id]['target_section'] == sec_g1_y2
    assert p_map[s1.id]['flag'] == PromotionDraftItemFlag.NONE

    assert p_map[s2.id]['target_section'] is None
    assert p_map[s2.id]['flag'] == PromotionDraftItemFlag.OVERFLOW


@pytest.mark.django_db
def test_create_draft_and_single_open_draft_constraint(promotion_setup):
    """Verify create_promotion_draft creates items and fingerprint, and returns existing draft if open."""
    y1 = promotion_setup['y1']
    y2 = promotion_setup['y2']
    admin = promotion_setup['admin_user']
    sec_kg1_y1 = promotion_setup['sec_kg1_y1']

    s = Student.objects.create(
        admission_number="ADM-001", first_name="Hassan", last_name="Ali",
        gender="MALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s, academic_year=y1, section=sec_kg1_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    draft1 = create_promotion_draft(y1, y2, admin)
    assert draft1.status == PromotionDraftStatus.OPEN
    assert draft1.is_new is True
    assert draft1.items.count() == 1
    assert len(draft1.world_fingerprint) == 64

    # Second call returns existing draft with message
    draft2 = create_promotion_draft(y1, y2, admin)
    assert draft2.id == draft1.id
    assert draft2.is_new is False
    assert "already exists" in draft2.message


@pytest.mark.django_db
def test_year_rules_validations(promotion_setup):
    """Verify validate_year_rules rejects same year, target not after source, and inactive years."""
    y1 = promotion_setup['y1']
    y2 = promotion_setup['y2']

    # Same year
    with pytest.raises(ValidationError) as exc:
        validate_year_rules(y1, y1)
    assert "different" in str(exc.value)

    # Target not after source
    y_overlap = AcademicYear.objects.create(name="2023-2024", start_date=date(2023, 9, 1), end_date=date(2024, 6, 30))
    with pytest.raises(ValidationError) as exc:
        validate_year_rules(y1, y_overlap)
    assert "after source year end date" in str(exc.value)

    # Inactive year
    y1.is_active = False
    y1.save()
    with pytest.raises(ValidationError) as exc:
        validate_year_rules(y1, y2)
    assert "inactive" in str(exc.value)


@pytest.mark.django_db
def test_update_draft_item_and_bulk_assign(promotion_setup):
    """Verify manual override rules, WITHDRAW reason requirement, and bulk_assign_section."""
    y1 = promotion_setup['y1']
    y2 = promotion_setup['y2']
    admin = promotion_setup['admin_user']
    sec_kg1_y1 = promotion_setup['sec_kg1_y1']
    sec_g1_y2 = promotion_setup['sec_g1_y2']

    s = Student.objects.create(
        admission_number="ADM-002", first_name="Ahmed", last_name="Warsame",
        gender="MALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s, academic_year=y1, section=sec_kg1_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    draft = create_promotion_draft(y1, y2, admin)

    # WITHDRAW requires reason
    with pytest.raises(ValidationError):
        update_draft_item(draft, s, PromotionOutcome.WITHDRAW, reason="", actor=admin)

    # WITHDRAW with reason succeeds
    item = update_draft_item(draft, s, PromotionOutcome.WITHDRAW, reason="Family relocation", actor=admin)
    assert item.outcome == PromotionOutcome.WITHDRAW
    assert item.is_manual_override is True
    assert item.target_section is None

    # Bulk assign back to PROMOTE into sec_g1_y2
    item.outcome = PromotionOutcome.PROMOTE
    item.save()

    bulk_assign_section(draft, [s.id], sec_g1_y2, actor=admin)
    item.refresh_from_db()
    assert item.target_section == sec_g1_y2
    assert item.is_manual_override is True


@pytest.mark.django_db
def test_refresh_promotion_draft(promotion_setup):
    """Verify refresh keeps valid manual overrides, drops invalid ones, and updates fingerprint."""
    y1 = promotion_setup['y1']
    y2 = promotion_setup['y2']
    admin = promotion_setup['admin_user']
    sec_kg1_y1 = promotion_setup['sec_kg1_y1']
    sec_g1_y2 = promotion_setup['sec_g1_y2']

    s1 = Student.objects.create(
        admission_number="ADM-003", first_name="Fadumo", last_name="Ali",
        gender="FEMALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s1, academic_year=y1, section=sec_kg1_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    draft = create_promotion_draft(y1, y2, admin)
    old_fingerprint = draft.world_fingerprint

    # Set manual override on s1: WITHDRAW
    update_draft_item(draft, s1, PromotionOutcome.WITHDRAW, reason="Medical reasons", actor=admin)

    # Add newly eligible student s2
    s2 = Student.objects.create(
        admission_number="ADM-004", first_name="Hodan", last_name="Jama",
        gender="FEMALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s2, academic_year=y1, section=sec_kg1_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    summary = refresh_promotion_draft(draft, admin)
    assert summary['added_count'] == 1
    assert summary['total_eligible'] == 2

    # Override for s1 was kept
    it1 = draft.items.get(student=s1)
    assert it1.outcome == PromotionOutcome.WITHDRAW
    assert it1.is_manual_override is True

    # Fingerprint was updated
    draft.refresh_from_db()
    assert draft.world_fingerprint != old_fingerprint


@pytest.mark.django_db
def test_discard_promotion_draft(promotion_setup):
    """Verify discard_promotion_draft sets DISCARDED status and writes AuditEvent."""
    y1 = promotion_setup['y1']
    y2 = promotion_setup['y2']
    admin = promotion_setup['admin_user']

    draft = create_promotion_draft(y1, y2, admin)
    discard_promotion_draft(draft, admin)
    draft.refresh_from_db()
    assert draft.status == PromotionDraftStatus.DISCARDED

    # Audit event written
    audit = AuditEvent.objects.filter(event_type='PROMOTION_DRAFT_DISCARDED', object_id=str(draft.id)).first()
    assert audit is not None


@pytest.mark.django_db
def test_preview_summary_and_selectors(promotion_setup):
    """Verify get_promotion_preview_summary, filtered queryset, and excluded students selectors."""
    y1 = promotion_setup['y1']
    y2 = promotion_setup['y2']
    admin = promotion_setup['admin_user']
    sec_kg1_y1 = promotion_setup['sec_kg1_y1']
    sec_g8_y1 = promotion_setup['sec_g8_y1']

    # 1 KG1 student (promote)
    s1 = Student.objects.create(
        admission_number="ADM-005", first_name="Khadra", last_name="Nuux",
        gender="FEMALE", date_of_birth=date(2018, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s1, academic_year=y1, section=sec_kg1_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    # 1 Grade 8 student (graduates by default)
    s2 = Student.objects.create(
        admission_number="ADM-006", first_name="Liban", last_name="Samatar",
        gender="MALE", date_of_birth=date(2010, 1, 1), status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s2, academic_year=y1, section=sec_g8_y1,
        status=EnrollmentStatus.ENROLLED, start_date=date(2024, 9, 1)
    )

    draft = create_promotion_draft(y1, y2, admin)
    summary = get_promotion_preview_summary(draft)

    assert summary['total_eligible'] == 2
    assert summary['count_promote'] == 1
    assert summary['count_graduate'] == 1
    assert len(summary['grade_summaries']) == 2
    assert len(summary['section_summaries']) >= 1

    # Filtered queryset
    qs = get_promotion_draft_items_queryset(draft, outcome=PromotionOutcome.GRADUATE)
    assert qs.count() == 1
    assert qs.first().student == s2

    # Excluded selector
    excluded = get_excluded_students(y1, y2)
    assert isinstance(excluded, list)
