from django.db import transaction
from django.core.exceptions import ValidationError
from apps.academics.models import AcademicYear, Term, GradeLevel, Section, Subject, GradeLevelSubject

_ARCHIVE_BLOCKERS = []


def register_archive_blocker(blocker_func, prepend=False):
    """Register a callback function to check whether an academic entity can be safely archived/deleted."""
    if blocker_func not in _ARCHIVE_BLOCKERS:
        if prepend:
            _ARCHIVE_BLOCKERS.insert(0, blocker_func)
        else:
            _ARCHIVE_BLOCKERS.append(blocker_func)


def can_archive_entity(entity_type, entity_obj):
    """Check all registered archive blockers to see if an entity can be archived."""
    for blocker in _ARCHIVE_BLOCKERS:
        is_blocked, reason = blocker(entity_type, entity_obj)
        if is_blocked:
            return False, reason
    return True, ""


@transaction.atomic
def set_current_academic_year(year_id):
    """Atomic service to set target year as current. Ordered to avoid violating partial unique constraint."""
    target_year = AcademicYear.objects.select_for_update().get(id=year_id)
    
    # Step 1: Unset is_current=False on existing current year first
    AcademicYear.objects.filter(is_current=True).exclude(id=target_year.id).update(is_current=False)
    
    # Step 2: Set is_current=True on target year
    target_year.is_current = True
    target_year.full_clean()
    target_year.save()
    return target_year


@transaction.atomic
def copy_sections_from_previous_year(source_year_id, target_year_id, preview_only=False):
    """Clones sections from source academic year into target academic year."""
    source_year = AcademicYear.objects.get(id=source_year_id)
    target_year = AcademicYear.objects.get(id=target_year_id)

    source_sections = Section.objects.filter(academic_year=source_year, is_active=True).select_related('grade_level', 'shift')
    existing_target_sections = set(
        Section.objects.filter(academic_year=target_year).values_list('grade_level_id', 'name')
    )

    items_to_create = []
    created_sections = []

    for sec in source_sections:
        if (sec.grade_level_id, sec.name) not in existing_target_sections:
            item_data = {
                'grade_level': sec.grade_level,
                'academic_year': target_year,
                'shift': sec.shift,
                'name': sec.name,
                'capacity': sec.capacity,
                'is_active': True,
            }
            items_to_create.append(item_data)

    if preview_only:
        return items_to_create

    for item in items_to_create:
        section = Section.objects.create(**item)
        created_sections.append(section)

    return created_sections


@transaction.atomic
def archive_section(section, actor=None):
    """Archives a section if no registered blockers exist."""
    return archive_academic_entity('section', section, actor=actor)


@transaction.atomic
def archive_academic_entity(entity_type, entity_obj, actor=None):
    """Archives an academic entity (academic_year, term, grade_level, section, subject) respecting archive-blocker registry."""
    if entity_type == 'academic_year' and getattr(entity_obj, 'is_current', False):
        raise ValidationError("Cannot archive the currently active Academic Year.")

    can_archive, reason = can_archive_entity(entity_type, entity_obj)
    if not can_archive:
        raise ValidationError(f"Cannot archive {entity_type}: {reason}")

    entity_obj.is_active = False
    entity_obj.save()
    return entity_obj

