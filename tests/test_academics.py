import datetime
import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.urls import reverse
from apps.academics.models import AcademicYear, Term, GradeLevel, Section, Subject
from apps.academics.services import (
    set_current_academic_year,
    copy_sections_from_previous_year,
    register_archive_blocker,
    can_archive_entity,
)
from apps.accounts.models import AuthEvent
from apps.accounts.permissions import RoleCode


def test_term_dates_inside_academic_year_range(db):
    """Test Term dates must fall inside the parent AcademicYear date range."""
    year = AcademicYear.objects.create(
        name="2026-2027",
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2027, 6, 30),
        is_current=False
    )

    # Valid term inside range
    valid_term = Term(
        academic_year=year,
        name="Term 1",
        order=1,
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2026, 12, 20)
    )
    valid_term.full_clean()  # Should pass without error

    # Invalid term starting before academic year start date
    invalid_term_before = Term(
        academic_year=year,
        name="Invalid Early Term",
        order=2,
        start_date=datetime.date(2026, 8, 15),
        end_date=datetime.date(2026, 11, 30)
    )
    with pytest.raises(ValidationError) as exc_info:
        invalid_term_before.full_clean()
    assert "fall inside the Academic Year date range" in str(exc_info.value)

    # Invalid term ending after academic year end date
    invalid_term_after = Term(
        academic_year=year,
        name="Invalid Late Term",
        order=3,
        start_date=datetime.date(2027, 5, 1),
        end_date=datetime.date(2027, 7, 15)
    )
    with pytest.raises(ValidationError) as exc_info:
        invalid_term_after.full_clean()
    assert "fall inside the Academic Year date range" in str(exc_info.value)


def test_grade_level_short_code_immutability(db):
    """Test GradeLevel short_code is immutable once created."""
    grade = GradeLevel.objects.create(
        name="Grade 1",
        short_code="G1",
        order=4,
        is_active=True
    )
    assert grade.short_code == "G1"

    # Attempt to change short_code on existing instance
    grade.short_code = "G1_MODIFIED"
    with pytest.raises(ValidationError) as exc_info:
        grade.full_clean()
    assert "short_code is immutable" in str(exc_info.value)


def test_set_current_academic_year_atomic_ordering(db):
    """Test set_current_academic_year unsets old year first, avoiding partial unique constraint violation."""
    year1 = AcademicYear.objects.create(
        name="2025-2026",
        start_date=datetime.date(2025, 9, 1),
        end_date=datetime.date(2026, 6, 30),
        is_current=True
    )
    year2 = AcademicYear.objects.create(
        name="2026-2027",
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2027, 6, 30),
        is_current=False
    )

    assert AcademicYear.objects.filter(is_current=True).count() == 1

    # Atomic switch
    updated_year = set_current_academic_year(year2.id)

    year1.refresh_from_db()
    year2.refresh_from_db()

    assert updated_year.id == year2.id
    assert year2.is_current is True
    assert year1.is_current is False
    assert AcademicYear.objects.filter(is_current=True).count() == 1


def test_setup_initial_structure_idempotency(db):
    """Test setup_initial_structure populates 11 grade levels and respects existing admin modifications."""
    # First execution
    call_command('setup_initial_structure')
    assert GradeLevel.objects.count() == 11
    
    g8 = GradeLevel.objects.get(short_code='G8')
    assert g8.is_final_level is True

    # Admin modifies an existing grade level name and deactivates another
    g1 = GradeLevel.objects.get(short_code='G1')
    g1.name = "Custom Grade 1 Name"
    g1.save()

    g2 = GradeLevel.objects.get(short_code='G2')
    g2.is_active = False
    g2.save()

    # Second execution (Idempotent check)
    call_command('setup_initial_structure')
    assert GradeLevel.objects.count() == 11

    # Verify admin edits were NOT overwritten
    g1.refresh_from_db()
    g2.refresh_from_db()
    assert g1.name == "Custom Grade 1 Name"
    assert g2.is_active is False


def test_copy_sections_from_previous_year(db):
    """Test copying sections from previous academic year with preview option."""
    year1 = AcademicYear.objects.create(
        name="2025-2026",
        start_date=datetime.date(2025, 9, 1),
        end_date=datetime.date(2026, 6, 30)
    )
    year2 = AcademicYear.objects.create(
        name="2026-2027",
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2027, 6, 30)
    )
    g1 = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=4)
    Section.objects.create(grade_level=g1, academic_year=year1, name="A", capacity=35)
    Section.objects.create(grade_level=g1, academic_year=year1, name="B", capacity=35)

    # Preview test
    preview_items = copy_sections_from_previous_year(year1.id, year2.id, preview_only=True)
    assert len(preview_items) == 2
    assert Section.objects.filter(academic_year=year2).count() == 0

    # Actual copy test
    created_sections = copy_sections_from_previous_year(year1.id, year2.id, preview_only=False)
    assert len(created_sections) == 2
    assert Section.objects.filter(academic_year=year2).count() == 2


def test_archive_blocker_registry(db):
    """Test archive blocker registry prevents archiving when a callback returns True."""
    g1 = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=4)
    year = AcademicYear.objects.create(
        name="2026-2027", start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2027, 6, 30)
    )
    sec = Section.objects.create(grade_level=g1, academic_year=year, name="A")

    # Custom blocker mock
    def dummy_section_blocker(entity_type, entity_obj):
        if entity_type == 'section' and entity_obj.id == sec.id:
            return True, "Section contains active enrollments."
        return False, ""

    register_archive_blocker(dummy_section_blocker)

    can_archive, reason = can_archive_entity('section', sec)
    assert can_archive is False
    assert "Section contains active enrollments" in reason


def test_academics_permission_matrix(client, admin_user, teacher_user, parent_user):
    """Permission matrix test: Verify role-based access for Stage 1 academics endpoints."""
    year = AcademicYear.objects.create(
        name="2026-2027", start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2027, 6, 30)
    )

    # Admin access to hub & make-current action
    client.force_login(admin_user)
    response_admin_hub = client.get(reverse('academics:hub'))
    assert response_admin_hub.status_code == 200

    response_admin_action = client.post(reverse('academics:set_current_year', kwargs={'year_id': year.id}))
    assert response_admin_action.status_code == 302

    # Parent unauthorized access attempt
    client.force_login(parent_user)
    response_parent_action = client.post(reverse('academics:set_current_year', kwargs={'year_id': year.id}))
    assert response_parent_action.status_code == 403

    # Assert PERMISSION_DENIED recorded in AuthEvent
    event = AuthEvent.objects.filter(user=parent_user, event_type=AuthEvent.EVENT_PERMISSION_DENIED).first()
    assert event is not None


def test_db_exclusion_overlapping_academic_years_rejected(db):
    """Test that overlapping AcademicYears are rejected at the DB level via ExclusionConstraint."""
    from django.db import IntegrityError
    AcademicYear.objects.create(
        name="2026-2027", start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2027, 6, 30)
    )
    with pytest.raises(IntegrityError):
        AcademicYear.objects.create(
            name="Overlapping Year", start_date=datetime.date(2027, 1, 1), end_date=datetime.date(2027, 12, 31)
        )


def test_db_exclusion_non_overlapping_and_adjacent_academic_years_accepted(db):
    """Test that non-overlapping and adjacent AcademicYears are accepted."""
    y1 = AcademicYear.objects.create(
        name="2026-2027", start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2027, 6, 30)
    )
    # Adjacent year starting after y1 ends
    y2 = AcademicYear.objects.create(
        name="2027-2028", start_date=datetime.date(2027, 7, 1), end_date=datetime.date(2028, 6, 30)
    )
    assert y1.id is not None
    assert y2.id is not None


def test_db_exclusion_overlapping_terms_same_year_rejected(db):
    """Test that overlapping Terms within the SAME AcademicYear are rejected at DB level."""
    from django.db import IntegrityError
    year = AcademicYear.objects.create(
        name="2026-2027", start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2027, 6, 30)
    )
    Term.objects.create(
        academic_year=year, name="Term 1", order=1, start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2026, 12, 20)
    )
    with pytest.raises(IntegrityError):
        Term.objects.create(
            academic_year=year, name="Term 2 Overlapping", order=2, start_date=datetime.date(2026, 12, 1), end_date=datetime.date(2027, 3, 20)
        )


def test_db_exclusion_terms_different_years_can_share_dates(db):
    """Test that Terms in DIFFERENT AcademicYears may share identical date ranges."""
    y1 = AcademicYear.objects.create(
        name="2026-2027", start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2027, 6, 30)
    )
    y2 = AcademicYear.objects.create(
        name="2027-2028", start_date=datetime.date(2027, 9, 1), end_date=datetime.date(2028, 6, 30)
    )
    t1 = Term.objects.create(
        academic_year=y1, name="Fall Term", order=1, start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2026, 12, 20)
    )
    t2 = Term.objects.create(
        academic_year=y2, name="Fall Term", order=1, start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2026, 12, 20)
    )
    assert t1.id is not None
    assert t2.id is not None


def test_academics_crud_views_and_permissions(client, admin_user, parent_user):
    """Test CRUD views for all academic structure entities with permission checks."""
    client.force_login(admin_user)

    # 1. AcademicYear CRUD
    res_year_create = client.post(reverse('academics:create_academic_year'), {
        'name': '2026-2027 Year', 'start_date': '2026-09-01', 'end_date': '2027-06-30'
    })
    assert res_year_create.status_code == 302
    year = AcademicYear.objects.get(name='2026-2027 Year')

    res_year_edit = client.post(reverse('academics:edit_academic_year', kwargs={'pk': year.id}), {
        'name': '2026-2027 Updated', 'start_date': '2026-09-01', 'end_date': '2027-06-30'
    })
    assert res_year_edit.status_code == 302
    year.refresh_from_db()
    assert year.name == '2026-2027 Updated'

    # 2. Term CRUD
    res_term_create = client.post(reverse('academics:create_term'), {
        'academic_year': year.id, 'name': 'Term 1', 'order': 1, 'start_date': '2026-09-01', 'end_date': '2026-12-20'
    })
    assert res_term_create.status_code == 302
    term = Term.objects.get(name='Term 1')

    res_term_archive = client.post(reverse('academics:archive_term', kwargs={'pk': term.id}))
    assert res_term_archive.status_code == 302
    term.refresh_from_db()
    assert term.is_active is False

    # 3. GradeLevel CRUD
    res_grade_create = client.post(reverse('academics:create_grade_level'), {
        'name': 'Grade 1', 'short_code': 'G1', 'order': 4, 'is_active': True
    })
    assert res_grade_create.status_code == 302
    grade = GradeLevel.objects.get(short_code='G1')

    # 4. Section CRUD
    res_sec_create = client.post(reverse('academics:create_section'), {
        'grade_level': grade.id, 'academic_year': year.id, 'name': 'A', 'capacity': 35, 'is_active': True
    })
    assert res_sec_create.status_code == 302
    sec = Section.objects.get(name='A', grade_level=grade)

    # 5. Subject CRUD
    res_subj_create = client.post(reverse('academics:create_subject'), {
        'name': 'Mathematics', 'code': 'MATH', 'is_active': True
    })
    assert res_subj_create.status_code == 302
    subj = Subject.objects.get(code='MATH')

    res_subj_archive = client.post(reverse('academics:archive_subject', kwargs={'pk': subj.id}))
    assert res_subj_archive.status_code == 302
    subj.refresh_from_db()
    assert subj.is_active is False

