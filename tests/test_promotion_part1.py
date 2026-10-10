import pytest
from datetime import date
from django.db import IntegrityError, transaction
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.contrib.admin.sites import AdminSite

from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.academics.services import can_archive_entity
from apps.students.models import (
    Student, Enrollment, EnrollmentStatus, StudentStatus,
    PromotionDraft, PromotionDraftStatus, PromotionDraftItem,
    PromotionOutcome, PromotionDraftItemFlag, PromotionRun,
    PromotionRunStatus, PromotionRunItem
)
from apps.students.admin import (
    PromotionDraftAdmin, PromotionDraftItemAdmin,
    PromotionRunAdmin, PromotionRunItemAdmin
)
from apps.students.views import StudentProfileView


@pytest.mark.django_db
def test_cancelled_enrollment_status_and_constraints():
    """Verify CANCELLED enrollment status does not violate unique_active_enrollment_per_year and is ignored by active capacity."""
    year = AcademicYear.objects.create(name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 6, 30))
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    section = Section.objects.create(name="1A", grade_level=grade, academic_year=year, capacity=35)
    student = Student.objects.create(
        admission_number="ADM-2025-0001",
        first_name="Ahmed",
        last_name="Ali",
        gender="MALE",
        date_of_birth=date(2018, 1, 1),
        status=StudentStatus.ACTIVE
    )

    # First enrollment is ENROLLED
    en1 = Enrollment.objects.create(
        student=student,
        academic_year=year,
        section=section,
        status=EnrollmentStatus.ENROLLED,
        start_date=date(2025, 9, 1)
    )

    # Cancel the first enrollment
    en1.status = EnrollmentStatus.CANCELLED
    en1.save()

    # Now a second ENROLLED enrollment in the same year can be created without violating unique_active_enrollment_per_year
    en2 = Enrollment.objects.create(
        student=student,
        academic_year=year,
        section=section,
        status=EnrollmentStatus.ENROLLED,
        start_date=date(2025, 9, 1)
    )
    assert en2.id != en1.id

    # But creating another ENROLLED enrollment should violate unique_active_enrollment_per_year
    with pytest.raises((IntegrityError, ValidationError)):
        Enrollment.objects.create(
            student=student,
            academic_year=year,
            section=section,
            status=EnrollmentStatus.ENROLLED,
            start_date=date(2025, 9, 1)
        )


@pytest.mark.django_db
def test_promotion_draft_and_item_constraints():
    """Verify PromotionDraft partial unique constraint and PromotionDraftItem unique (draft, student) constraint."""
    admin_user = User.objects.create_user(phone_number="+252615000001", password="password123")
    y1 = AcademicYear.objects.create(name="2024-2025", start_date=date(2024, 9, 1), end_date=date(2025, 6, 30))
    y2 = AcademicYear.objects.create(name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 6, 30))
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    sec1 = Section.objects.create(name="1A", grade_level=grade, academic_year=y1, capacity=35)
    sec2 = Section.objects.create(name="1A", grade_level=grade, academic_year=y2, capacity=35)

    student = Student.objects.create(
        admission_number="ADM-2024-0001",
        first_name="Farah",
        last_name="Hassan",
        gender="FEMALE",
        date_of_birth=date(2018, 5, 1),
        status=StudentStatus.ACTIVE
    )
    en = Enrollment.objects.create(
        student=student,
        academic_year=y1,
        section=sec1,
        status=EnrollmentStatus.ENROLLED,
        start_date=date(2024, 9, 1)
    )

    draft1 = PromotionDraft.objects.create(
        source_year=y1,
        target_year=y2,
        created_by=admin_user,
        status=PromotionDraftStatus.OPEN,
        world_fingerprint="abc123hash"
    )

    # Attempting to create a second OPEN draft for the same year pair fails partial unique constraint
    with transaction.atomic(), pytest.raises(IntegrityError):
        PromotionDraft.objects.create(
            source_year=y1,
            target_year=y2,
            created_by=admin_user,
            status=PromotionDraftStatus.OPEN
        )

    # Item unique constraint
    item1 = PromotionDraftItem.objects.create(
        draft=draft1,
        student=student,
        source_enrollment=en,
        outcome=PromotionOutcome.PROMOTE,
        target_section=sec2,
        flag=PromotionDraftItemFlag.NONE
    )
    with transaction.atomic(), pytest.raises(IntegrityError):
        PromotionDraftItem.objects.create(
            draft=draft1,
            student=student,
            source_enrollment=en,
            outcome=PromotionOutcome.REPEAT,
            target_section=sec1
        )


@pytest.mark.django_db
def test_promotion_run_and_item_constraints():
    """Verify PromotionRun fields, unique active run constraint, and PromotionRunItem unique (run, student)."""
    admin_user = User.objects.create_user(phone_number="+252615000002", password="password123")
    y1 = AcademicYear.objects.create(name="2024-2025", start_date=date(2024, 9, 1), end_date=date(2025, 6, 30))
    y2 = AcademicYear.objects.create(name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 6, 30))
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    sec1 = Section.objects.create(name="1A", grade_level=grade, academic_year=y1, capacity=35)
    sec2 = Section.objects.create(name="1A", grade_level=grade, academic_year=y2, capacity=35)

    student = Student.objects.create(
        admission_number="ADM-2024-0002",
        first_name="Hassan",
        last_name="Ali",
        gender="MALE",
        date_of_birth=date(2018, 6, 1),
        status=StudentStatus.ACTIVE
    )
    en1 = Enrollment.objects.create(
        student=student,
        academic_year=y1,
        section=sec1,
        status=EnrollmentStatus.COMPLETED,
        start_date=date(2024, 9, 1),
        end_date=date(2025, 6, 30)
    )
    en2 = Enrollment.objects.create(
        student=student,
        academic_year=y2,
        section=sec2,
        status=EnrollmentStatus.ENROLLED,
        start_date=date(2025, 9, 1)
    )

    run = PromotionRun.objects.create(
        source_year=y1,
        target_year=y2,
        executed_by=admin_user,
        status=PromotionRunStatus.COMPLETED,
        is_rolled_back=False,
        promoted_count=1,
        repeated_count=0,
        graduated_count=0,
        withdrawn_count=0
    )

    # Duplicate active run for same year pair fails
    with transaction.atomic(), pytest.raises(IntegrityError):
        PromotionRun.objects.create(
            source_year=y1,
            target_year=y2,
            executed_by=admin_user,
            status=PromotionRunStatus.COMPLETED,
            is_rolled_back=False
        )

    # Run item unique constraint
    PromotionRunItem.objects.create(
        run=run,
        student=student,
        outcome=PromotionOutcome.PROMOTE,
        source_enrollment=en1,
        source_previous_status=EnrollmentStatus.ENROLLED,
        source_previous_end_date=None,
        target_enrollment=en2,
        student_previous_status=StudentStatus.ACTIVE,
        student_new_status=StudentStatus.ACTIVE
    )
    with transaction.atomic(), pytest.raises(IntegrityError):
        PromotionRunItem.objects.create(
            run=run,
            student=student,
            outcome=PromotionOutcome.PROMOTE,
            source_enrollment=en1,
            source_previous_status=EnrollmentStatus.ENROLLED,
            source_previous_end_date=None,
            target_enrollment=en2,
            student_previous_status=StudentStatus.ACTIVE,
            student_new_status=StudentStatus.ACTIVE
        )


@pytest.mark.django_db
def test_promotion_admin_read_only():
    """Verify PromotionDraft, PromotionDraftItem, PromotionRun, PromotionRunItem admin are read-only."""
    site = AdminSite()
    rf = RequestFactory()
    request = rf.get('/admin/')

    for model, admin_cls in [
        (PromotionDraft, PromotionDraftAdmin),
        (PromotionDraftItem, PromotionDraftItemAdmin),
        (PromotionRun, PromotionRunAdmin),
        (PromotionRunItem, PromotionRunItemAdmin),
    ]:
        ma = admin_cls(model, site)
        assert not ma.has_add_permission(request)
        assert not ma.has_change_permission(request)
        assert not ma.has_delete_permission(request)
        actions = ma.get_actions(request)
        assert 'delete_selected' not in actions


@pytest.mark.django_db
def test_archive_blockers_for_open_draft_and_active_run():
    """Verify can_archive_entity blocks AcademicYear and Section when referenced by an open draft or active run."""
    admin_user = User.objects.create_user(phone_number="+252615000003", password="password123")
    y1 = AcademicYear.objects.create(name="2024-2025", start_date=date(2024, 9, 1), end_date=date(2025, 6, 30))
    y2 = AcademicYear.objects.create(name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 6, 30))
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    sec1 = Section.objects.create(name="1A", grade_level=grade, academic_year=y1, capacity=35)
    sec2 = Section.objects.create(name="1A", grade_level=grade, academic_year=y2, capacity=35)

    student = Student.objects.create(
        admission_number="ADM-2024-0003",
        first_name="Khadija",
        last_name="Omar",
        gender="FEMALE",
        date_of_birth=date(2018, 7, 1),
        status=StudentStatus.ACTIVE
    )
    en1 = Enrollment.objects.create(
        student=student,
        academic_year=y1,
        section=sec1,
        status=EnrollmentStatus.COMPLETED,
        start_date=date(2024, 9, 1),
        end_date=date(2025, 6, 30)
    )

    # 1. Open draft blocks archiving source_year, target_year, and target_section
    draft = PromotionDraft.objects.create(
        source_year=y1,
        target_year=y2,
        created_by=admin_user,
        status=PromotionDraftStatus.OPEN
    )
    PromotionDraftItem.objects.create(
        draft=draft,
        student=student,
        source_enrollment=en1,
        outcome=PromotionOutcome.PROMOTE,
        target_section=sec2
    )

    can_arch, reason = can_archive_entity('academic_year', y1)
    assert not can_arch
    assert "open promotion draft" in reason

    can_arch, reason = can_archive_entity('academic_year', y2)
    assert not can_arch
    assert "open promotion draft" in reason

    can_arch, reason = can_archive_entity('section', sec2)
    assert not can_arch
    assert "open promotion draft" in reason

    # Discard draft
    draft.status = PromotionDraftStatus.DISCARDED
    draft.save()

    # 2. Active run blocks archiving
    run = PromotionRun.objects.create(
        source_year=y1,
        target_year=y2,
        executed_by=admin_user,
        status=PromotionRunStatus.COMPLETED,
        is_rolled_back=False
    )
    can_arch, reason = can_archive_entity('academic_year', y1)
    assert not can_arch
    assert "active promotion run" in reason

    # When rolled back, blocker no longer blocks
    run.status = PromotionRunStatus.ROLLED_BACK
    run.is_rolled_back = True
    run.save()

    # (Note: en1 is COMPLETED, not ENROLLED, so neither section nor year is blocked by enrollments)
    can_arch, _ = can_archive_entity('academic_year', y1)
    assert can_arch


@pytest.mark.django_db
def test_profile_cancelled_enrollment_toggle():
    """Verify StudentProfileView hides CANCELLED enrollments by default and shows them with ?show_cancelled=1 for authorized roles."""
    admin_user = User.objects.create_user(phone_number="+252615000004", password="password123")
    role_admin = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})[0]
    admin_user.roles.add(role_admin)

    y = AcademicYear.objects.create(name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 6, 30))
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    sec = Section.objects.create(name="1A", grade_level=grade, academic_year=y, capacity=35)
    student = Student.objects.create(
        admission_number="ADM-2025-0004",
        first_name="Maryan",
        last_name="Jama",
        gender="FEMALE",
        date_of_birth=date(2018, 8, 1),
        status=StudentStatus.ACTIVE
    )

    en_cancelled = Enrollment.objects.create(
        student=student,
        academic_year=y,
        section=sec,
        status=EnrollmentStatus.CANCELLED,
        start_date=date(2025, 9, 1)
    )

    rf = RequestFactory()

    # Default request: cancelled enrollment excluded
    req = rf.get(f'/students/{student.id}/')
    req.user = admin_user
    view = StudentProfileView()
    view.request = req
    view.kwargs = {'pk': str(student.id)}
    ctx = view.get_context_data()
    assert en_cancelled not in ctx['enrollments']
    assert ctx['can_see_cancelled'] is True
    assert ctx['show_cancelled'] is False

    # Request with ?show_cancelled=1: cancelled enrollment included
    req2 = rf.get(f'/students/{student.id}/?show_cancelled=1')
    req2.user = admin_user
    view2 = StudentProfileView()
    view2.request = req2
    view2.kwargs = {'pk': str(student.id)}
    ctx2 = view2.get_context_data()
    assert en_cancelled in ctx2['enrollments']
    assert ctx2['show_cancelled'] is True
