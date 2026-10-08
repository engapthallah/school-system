import hashlib
from collections import namedtuple
from django.db import transaction
from django.db.models import Q, Count, Prefetch
from django.core.exceptions import ValidationError

from django.utils import timezone
from simple_history.utils import bulk_create_with_history, bulk_update_with_history

from apps.core.services import record_audit_event
from apps.accounts.permissions import RoleCode, user_has_any_role
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.students.models import (
    Student, Enrollment, EnrollmentStatus, StudentStatus, StudentStatusChange,
    PromotionDraft, PromotionDraftStatus, PromotionDraftItem,
    PromotionOutcome, PromotionDraftItemFlag, PromotionRun,
    PromotionRunStatus, PromotionRunItem
)

# Status Transition Maps
ALLOWED_STATUS_TRANSITIONS = {
    StudentStatus.APPLICANT: [StudentStatus.ACTIVE, StudentStatus.WITHDRAWN],
    StudentStatus.ACTIVE: [StudentStatus.SUSPENDED, StudentStatus.TRANSFERRED, StudentStatus.GRADUATED, StudentStatus.WITHDRAWN],
    StudentStatus.SUSPENDED: [StudentStatus.ACTIVE, StudentStatus.WITHDRAWN, StudentStatus.TRANSFERRED],
    StudentStatus.WITHDRAWN: [StudentStatus.ACTIVE],
    StudentStatus.TRANSFERRED: [StudentStatus.ACTIVE],
    StudentStatus.GRADUATED: [],
}

ROLLBACK_STATUS_TRANSITIONS = {
    StudentStatus.GRADUATED: [StudentStatus.ACTIVE],
    StudentStatus.WITHDRAWN: [StudentStatus.ACTIVE],
}



class ExclusionReason:
    ARCHIVED = 'ARCHIVED'
    APPLICANT = 'APPLICANT'
    SUSPENDED = 'SUSPENDED'
    TRANSFERRED = 'TRANSFERRED'
    WITHDRAWN = 'WITHDRAWN'
    GRADUATED = 'GRADUATED'
    NO_ENROLLED_ENROLLMENT = 'NO_ENROLLED_ENROLLMENT'
    ALREADY_ENROLLED_IN_TARGET = 'ALREADY_ENROLLED_IN_TARGET'

    DESCRIPTIONS = {
        ARCHIVED: 'Student is archived',
        APPLICANT: 'Student is an applicant',
        SUSPENDED: 'Student is currently suspended',
        TRANSFERRED: 'Student has transferred out',
        WITHDRAWN: 'Student is withdrawn',
        GRADUATED: 'Student has already graduated',
        NO_ENROLLED_ENROLLMENT: 'No active enrolled enrollment in source year',
        ALREADY_ENROLLED_IN_TARGET: 'Already holds an enrollment in the target year',
    }


def validate_year_rules(source_year, target_year):
    """
    Validates academic year rules for promotion (Section 2.4):
    - target_year != source_year
    - target_year must start after source_year ends
    - both years must be active and not archived
    - at most one non-rolled-back run per pair
    """
    if source_year.id == target_year.id:
        raise ValidationError("Source and target academic years must be different.")

    if target_year.start_date <= source_year.end_date:
        raise ValidationError(
            f"Target year start date ({target_year.start_date}) must be after source year end date ({source_year.end_date})."
        )

    if not source_year.is_active:
        raise ValidationError(f"Source academic year '{source_year.name}' is inactive.")

    if not target_year.is_active:
        raise ValidationError(f"Target academic year '{target_year.name}' is inactive.")

    active_run = PromotionRun.objects.filter(
        source_year=source_year,
        target_year=target_year,
        is_rolled_back=False
    ).first()
    if active_run:
        raise ValidationError(
            f"A promotion has already been executed for {source_year.name} -> {target_year.name} on {active_run.executed_at.strftime('%Y-%m-%d')}."
        )


def compute_world_fingerprint(source_year, target_year):
    """
    Computes a cryptographic fingerprint of all database state influencing promotion.
    If student status, enrollments, or section capacities change, the fingerprint changes.
    """
    hasher = hashlib.sha256()

    # 1. Academic years state
    hasher.update(f"SY:{source_year.id}:{source_year.start_date}:{source_year.end_date}:{source_year.is_active}".encode())
    hasher.update(f"TY:{target_year.id}:{target_year.start_date}:{target_year.end_date}:{target_year.is_active}".encode())

    # 2. Target sections (id, capacity, is_active)
    sections = Section.objects.filter(academic_year=target_year).order_by('id').values_list('id', 'capacity', 'is_active')
    for s_id, cap, act in sections:
        hasher.update(f"SEC:{s_id}:{cap}:{act}".encode())

    # 3. Target enrollments
    target_en = Enrollment.objects.filter(academic_year=target_year).exclude(status=EnrollmentStatus.CANCELLED).order_by('id').values_list('id', 'student_id', 'section_id', 'status')
    for e_id, st_id, sc_id, st in target_en:
        hasher.update(f"TE:{e_id}:{st_id}:{sc_id}:{st}".encode())

    # 4. Source enrollments
    source_en = Enrollment.objects.filter(academic_year=source_year).order_by('id').values_list('id', 'student_id', 'section_id', 'status')
    for e_id, st_id, sc_id, st in source_en:
        hasher.update(f"SE:{e_id}:{st_id}:{sc_id}:{st}".encode())

    # 5. Students state
    students = Student.objects.all().order_by('id').values_list('id', 'status', 'is_archived', 'first_name', 'last_name', 'admission_number')
    for st_id, st_status, arch, fn, ln, adm in students:
        hasher.update(f"ST:{st_id}:{st_status}:{arch}:{fn}:{ln}:{adm}".encode())

    return hasher.hexdigest()


def compute_eligibility(source_year, target_year):
    """
    Computes eligible and excluded students for promotion (Section 2.1).
    A student is eligible if:
    - not archived
    - status ACTIVE
    - exactly one ENROLLED enrollment in source_year
    - NO enrollment in target_year (any status except CANCELLED)
    
    Runs in a constant number of queries regardless of student count.
    """
    students_qs = Student.objects.all().annotate(
        source_enrolled_count=Count(
            'enrollments',
            filter=Q(enrollments__academic_year=source_year, enrollments__status=EnrollmentStatus.ENROLLED)
        ),
        target_enrollment_count=Count(
            'enrollments',
            filter=Q(enrollments__academic_year=target_year) & ~Q(enrollments__status=EnrollmentStatus.CANCELLED)
        )
    ).order_by('last_name', 'first_name', 'admission_number', 'id')

    source_enrollments = {
        e.student_id: e
        for e in Enrollment.objects.filter(
            academic_year=source_year,
            status=EnrollmentStatus.ENROLLED
        ).select_related('section__grade_level')
    }

    eligible = []
    excluded = []

    for s in students_qs:
        if s.is_archived:
            reason = ExclusionReason.ARCHIVED
            excluded.append({'student': s, 'reason': reason, 'description': ExclusionReason.DESCRIPTIONS[reason]})
        elif s.status == StudentStatus.APPLICANT:
            reason = ExclusionReason.APPLICANT
            excluded.append({'student': s, 'reason': reason, 'description': ExclusionReason.DESCRIPTIONS[reason]})
        elif s.status == StudentStatus.SUSPENDED:
            reason = ExclusionReason.SUSPENDED
            excluded.append({'student': s, 'reason': reason, 'description': ExclusionReason.DESCRIPTIONS[reason]})
        elif s.status == StudentStatus.TRANSFERRED:
            reason = ExclusionReason.TRANSFERRED
            excluded.append({'student': s, 'reason': reason, 'description': ExclusionReason.DESCRIPTIONS[reason]})
        elif s.status == StudentStatus.WITHDRAWN:
            reason = ExclusionReason.WITHDRAWN
            excluded.append({'student': s, 'reason': reason, 'description': ExclusionReason.DESCRIPTIONS[reason]})
        elif s.status == StudentStatus.GRADUATED:
            reason = ExclusionReason.GRADUATED
            excluded.append({'student': s, 'reason': reason, 'description': ExclusionReason.DESCRIPTIONS[reason]})
        elif s.target_enrollment_count > 0:
            reason = ExclusionReason.ALREADY_ENROLLED_IN_TARGET
            excluded.append({'student': s, 'reason': reason, 'description': ExclusionReason.DESCRIPTIONS[reason]})
        elif s.source_enrolled_count != 1:
            reason = ExclusionReason.NO_ENROLLED_ENROLLMENT
            excluded.append({'student': s, 'reason': reason, 'description': ExclusionReason.DESCRIPTIONS[reason]})
        else:
            enrollment = source_enrollments.get(s.id)
            if not enrollment:
                reason = ExclusionReason.NO_ENROLLED_ENROLLMENT
                excluded.append({'student': s, 'reason': reason, 'description': ExclusionReason.DESCRIPTIONS[reason]})
            else:
                eligible.append({'student': s, 'source_enrollment': enrollment})

    return {
        'eligible': eligible,
        'excluded': excluded
    }


def get_next_grade_map():
    """
    Builds a mapping from current GradeLevel ID to the next active GradeLevel.
    Skipped deactivated grades automatically. Final level maps to None.
    """
    active_grades = list(GradeLevel.objects.filter(is_active=True).order_by('order'))
    all_grades = list(GradeLevel.objects.all().order_by('order'))
    next_grade_map = {}

    for grade in all_grades:
        if grade.is_final_level:
            next_grade_map[grade.id] = None
        else:
            higher_active = [g for g in active_grades if g.order > grade.order]
            next_grade_map[grade.id] = higher_active[0] if higher_active else None

    return next_grade_map


def propose_sections_for_eligible(eligible_records, target_year):
    """
    Deterministic section proposal algorithm (Section 2.2, 2.3):
    - Final-level students -> GRADUATE, target_section=None, flag=NONE
    - All other students -> PROMOTE to next active GradeLevel
    - Sort students deterministically by (last_name, first_name, admission_number, id)
    - Fill target sections in section name order up to available capacity
    - Available capacity = section.capacity minus students ALREADY ENROLLED in target section
    - Students who do not fit -> OVERFLOW (target_section=None)
    - Grade with no active section -> NO_SECTION_FOR_GRADE (target_section=None)
    """
    next_grade_map = get_next_grade_map()

    # Pre-fetch target sections and existing enrolled counts in target year
    target_sections = list(
        Section.objects.filter(
            academic_year=target_year,
            is_active=True
        ).select_related('grade_level').order_by('grade_level__order', 'name')
    )

    already_enrolled = dict(
        Enrollment.objects.filter(
            academic_year=target_year,
            section__in=target_sections,
            status=EnrollmentStatus.ENROLLED
        ).values('section_id').annotate(c=Count('id')).values_list('section_id', 'c')
    )

    available_capacity = {
        sec.id: max(0, sec.capacity - already_enrolled.get(sec.id, 0))
        for sec in target_sections
    }

    # Group students by target grade
    students_by_target_grade = {}
    proposals = []

    for item in eligible_records:
        student = item['student']
        enrollment = item['source_enrollment']
        current_grade = enrollment.section.grade_level

        if current_grade.is_final_level:
            proposals.append({
                'student': student,
                'source_enrollment': enrollment,
                'outcome': PromotionOutcome.GRADUATE,
                'target_section': None,
                'flag': PromotionDraftItemFlag.NONE,
                'is_manual_override': False,
                'override_reason': ''
            })
        else:
            target_grade = next_grade_map.get(current_grade.id)
            if not target_grade:
                # No higher active grade level in the system
                proposals.append({
                    'student': student,
                    'source_enrollment': enrollment,
                    'outcome': PromotionOutcome.PROMOTE,
                    'target_section': None,
                    'flag': PromotionDraftItemFlag.INVALID,
                    'is_manual_override': False,
                    'override_reason': ''
                })
            else:
                if target_grade.id not in students_by_target_grade:
                    students_by_target_grade[target_grade.id] = []
                students_by_target_grade[target_grade.id].append({
                    'student': student,
                    'source_enrollment': enrollment,
                    'target_grade': target_grade
                })

    # For each target grade, sort deterministically and assign sections in name order
    for target_grade_id, students in students_by_target_grade.items():
        students.sort(key=lambda x: (
            x['student'].last_name.lower(),
            x['student'].first_name.lower(),
            x['student'].admission_number,
            str(x['student'].id)
        ))

        sections_for_grade = [s for s in target_sections if s.grade_level_id == target_grade_id]
        if not sections_for_grade:
            for s_info in students:
                proposals.append({
                    'student': s_info['student'],
                    'source_enrollment': s_info['source_enrollment'],
                    'outcome': PromotionOutcome.PROMOTE,
                    'target_section': None,
                    'flag': PromotionDraftItemFlag.NO_SECTION_FOR_GRADE,
                    'is_manual_override': False,
                    'override_reason': ''
                })
        else:
            sec_idx = 0
            num_secs = len(sections_for_grade)
            for s_info in students:
                # Find next section with available capacity
                assigned_sec = None
                while sec_idx < num_secs:
                    candidate_sec = sections_for_grade[sec_idx]
                    if available_capacity[candidate_sec.id] > 0:
                        assigned_sec = candidate_sec
                        available_capacity[candidate_sec.id] -= 1
                        break
                    else:
                        sec_idx += 1

                if assigned_sec:
                    proposals.append({
                        'student': s_info['student'],
                        'source_enrollment': s_info['source_enrollment'],
                        'outcome': PromotionOutcome.PROMOTE,
                        'target_section': assigned_sec,
                        'flag': PromotionDraftItemFlag.NONE,
                        'is_manual_override': False,
                        'override_reason': ''
                    })
                else:
                    proposals.append({
                        'student': s_info['student'],
                        'source_enrollment': s_info['source_enrollment'],
                        'outcome': PromotionOutcome.PROMOTE,
                        'target_section': None,
                        'flag': PromotionDraftItemFlag.OVERFLOW,
                        'is_manual_override': False,
                        'override_reason': ''
                    })

    return proposals


@transaction.atomic
def create_promotion_draft(source_year, target_year, actor, request=None):
    """
    Creates a new PromotionDraft between source_year and target_year (Section 4.2).
    Validates year rules, computes eligibility, proposes default outcomes and sections,
    bulk creates items, records world fingerprint, and writes AuditEvent.
    Fails if an OPEN draft already exists for the pair (returns that draft with a message).
    """
    validate_year_rules(source_year, target_year)

    # Check for existing open draft
    existing_open = PromotionDraft.objects.filter(
        source_year=source_year,
        target_year=target_year,
        status=PromotionDraftStatus.OPEN
    ).first()
    if existing_open:
        existing_open.is_new = False
        existing_open.message = "An open promotion draft already exists for these academic years."
        return existing_open

    # Compute eligibility and proposal
    eligibility = compute_eligibility(source_year, target_year)
    proposals = propose_sections_for_eligible(eligibility['eligible'], target_year)
    fingerprint = compute_world_fingerprint(source_year, target_year)

    draft = PromotionDraft.objects.create(
        source_year=source_year,
        target_year=target_year,
        created_by=actor,
        status=PromotionDraftStatus.OPEN,
        world_fingerprint=fingerprint
    )

    items_to_create = [
        PromotionDraftItem(
            draft=draft,
            student=p['student'],
            source_enrollment=p['source_enrollment'],
            outcome=p['outcome'],
            target_section=p['target_section'],
            is_manual_override=p['is_manual_override'],
            override_reason=p['override_reason'],
            flag=p['flag']
        )
        for p in proposals
    ]
    PromotionDraftItem.objects.bulk_create(items_to_create, batch_size=1000)

    record_audit_event(
        request=request,
        event_type='PROMOTION_DRAFT_CREATED',
        actor=actor,
        object_type='PromotionDraft',
        object_id=str(draft.id),
        metadata={
            'source_year_id': str(source_year.id),
            'target_year_id': str(target_year.id),
            'eligible_count': len(items_to_create),
            'excluded_count': len(eligibility['excluded'])
        }
    )

    draft.is_new = True
    draft.message = "Promotion draft created successfully."
    return draft


@transaction.atomic
def refresh_promotion_draft(draft, actor, request=None):
    """
    Refreshes an open promotion draft against current DB state (Section 4.3):
    - Recomputes eligibility and section capacity
    - Keeps valid manual overrides
    - Drops overrides for students no longer eligible
    - Adds newly eligible students
    - Updates world fingerprint and recalculates flags
    - Writes AuditEvent
    """
    if draft.status != PromotionDraftStatus.OPEN:
        raise ValidationError("Only OPEN drafts can be refreshed.")

    eligibility = compute_eligibility(draft.source_year, draft.target_year)
    eligible_map = {e['student'].id: e for e in eligibility['eligible']}

    existing_items = {
        item.student_id: item
        for item in draft.items.select_related(
            'student', 'target_section__grade_level', 'source_enrollment__section__grade_level'
        )
    }

    # 1. Drop items for students who are no longer eligible
    ineligible_student_ids = [sid for sid in existing_items if sid not in eligible_map]
    dropped_overrides_count = sum(
        1 for sid in ineligible_student_ids if existing_items[sid].is_manual_override
    )
    if ineligible_student_ids:
        PromotionDraftItem.objects.filter(draft=draft, student_id__in=ineligible_student_ids).delete()

    # 2. Identify manual overrides that remain valid
    next_grade_map = get_next_grade_map()
    valid_overrides = {}
    invalid_overrides_dropped = 0

    for sid, item in existing_items.items():
        if sid in ineligible_student_ids or not item.is_manual_override:
            continue

        el = eligible_map[sid]
        current_grade = el['source_enrollment'].section.grade_level
        is_valid = True

        if item.outcome == PromotionOutcome.GRADUATE:
            if not current_grade.is_final_level:
                is_valid = False
        elif item.outcome == PromotionOutcome.PROMOTE:
            if current_grade.is_final_level:
                is_valid = False
            elif item.target_section:
                next_g = next_grade_map.get(current_grade.id)
                if not next_g or item.target_section.grade_level_id != next_g.id or item.target_section.academic_year_id != draft.target_year_id or not item.target_section.is_active:
                    is_valid = False
        elif item.outcome == PromotionOutcome.REPEAT:
            if item.target_section:
                if item.target_section.grade_level_id != current_grade.id or item.target_section.academic_year_id != draft.target_year_id or not item.target_section.is_active:
                    is_valid = False
        elif item.outcome == PromotionOutcome.WITHDRAW:
            if not item.override_reason:
                is_valid = False

        if is_valid:
            valid_overrides[sid] = item
        else:
            invalid_overrides_dropped += 1

    # 3. For students needing proposals (new students or students whose overrides were dropped or default students)
    records_to_propose = [
        el for sid, el in eligible_map.items()
        if sid not in valid_overrides
    ]

    # Target sections and capacities
    target_sections = list(
        Section.objects.filter(
            academic_year=draft.target_year,
            is_active=True
        ).select_related('grade_level').order_by('grade_level__order', 'name')
    )

    already_enrolled = dict(
        Enrollment.objects.filter(
            academic_year=draft.target_year,
            section__in=target_sections,
            status=EnrollmentStatus.ENROLLED
        ).values('section_id').annotate(c=Count('id')).values_list('section_id', 'c')
    )

    # Pre-subtract seats held by retained valid manual overrides
    available_capacity = {
        sec.id: max(0, sec.capacity - already_enrolled.get(sec.id, 0))
        for sec in target_sections
    }
    for item in valid_overrides.values():
        if item.target_section_id and item.target_section_id in available_capacity:
            available_capacity[item.target_section_id] = max(0, available_capacity[item.target_section_id] - 1)

    # Propose default outcomes and sections for records_to_propose using available capacity
    students_by_target_grade = {}
    proposed_items = []

    for item in records_to_propose:
        student = item['student']
        enrollment = item['source_enrollment']
        current_grade = enrollment.section.grade_level

        if current_grade.is_final_level:
            proposed_items.append({
                'student': student,
                'source_enrollment': enrollment,
                'outcome': PromotionOutcome.GRADUATE,
                'target_section': None,
                'flag': PromotionDraftItemFlag.NONE,
                'is_manual_override': False,
                'override_reason': ''
            })
        else:
            target_grade = next_grade_map.get(current_grade.id)
            if not target_grade:
                proposed_items.append({
                    'student': student,
                    'source_enrollment': enrollment,
                    'outcome': PromotionOutcome.PROMOTE,
                    'target_section': None,
                    'flag': PromotionDraftItemFlag.INVALID,
                    'is_manual_override': False,
                    'override_reason': ''
                })
            else:
                if target_grade.id not in students_by_target_grade:
                    students_by_target_grade[target_grade.id] = []
                students_by_target_grade[target_grade.id].append({
                    'student': student,
                    'source_enrollment': enrollment,
                    'target_grade': target_grade
                })

    for target_grade_id, students in students_by_target_grade.items():
        students.sort(key=lambda x: (
            x['student'].last_name.lower(),
            x['student'].first_name.lower(),
            x['student'].admission_number,
            str(x['student'].id)
        ))
        sections_for_grade = [s for s in target_sections if s.grade_level_id == target_grade_id]
        if not sections_for_grade:
            for s_info in students:
                proposed_items.append({
                    'student': s_info['student'],
                    'source_enrollment': s_info['source_enrollment'],
                    'outcome': PromotionOutcome.PROMOTE,
                    'target_section': None,
                    'flag': PromotionDraftItemFlag.NO_SECTION_FOR_GRADE,
                    'is_manual_override': False,
                    'override_reason': ''
                })
        else:
            sec_idx = 0
            num_secs = len(sections_for_grade)
            for s_info in students:
                assigned_sec = None
                while sec_idx < num_secs:
                    candidate_sec = sections_for_grade[sec_idx]
                    if available_capacity[candidate_sec.id] > 0:
                        assigned_sec = candidate_sec
                        available_capacity[candidate_sec.id] -= 1
                        break
                    else:
                        sec_idx += 1

                if assigned_sec:
                    proposed_items.append({
                        'student': s_info['student'],
                        'source_enrollment': s_info['source_enrollment'],
                        'outcome': PromotionOutcome.PROMOTE,
                        'target_section': assigned_sec,
                        'flag': PromotionDraftItemFlag.NONE,
                        'is_manual_override': False,
                        'override_reason': ''
                    })
                else:
                    proposed_items.append({
                        'student': s_info['student'],
                        'source_enrollment': s_info['source_enrollment'],
                        'outcome': PromotionOutcome.PROMOTE,
                        'target_section': None,
                        'flag': PromotionDraftItemFlag.OVERFLOW,
                        'is_manual_override': False,
                        'override_reason': ''
                    })

    # 4. Save updates and create new items
    items_to_update = []
    items_to_create = []

    for p in proposed_items:
        sid = p['student'].id
        if sid in existing_items and sid not in ineligible_student_ids:
            it = existing_items[sid]
            it.outcome = p['outcome']
            it.target_section = p['target_section']
            it.is_manual_override = False
            it.override_reason = ''
            it.flag = p['flag']
            items_to_update.append(it)
        else:
            items_to_create.append(
                PromotionDraftItem(
                    draft=draft,
                    student=p['student'],
                    source_enrollment=p['source_enrollment'],
                    outcome=p['outcome'],
                    target_section=p['target_section'],
                    is_manual_override=False,
                    override_reason='',
                    flag=p['flag']
                )
            )

    if items_to_update:
        PromotionDraftItem.objects.bulk_update(
            items_to_update,
            ['outcome', 'target_section', 'is_manual_override', 'override_reason', 'flag'],
            batch_size=1000
        )

    if items_to_create:
        PromotionDraftItem.objects.bulk_create(items_to_create, batch_size=1000)

    # 5. Update fingerprint
    draft.world_fingerprint = compute_world_fingerprint(draft.source_year, draft.target_year)
    draft.save(update_fields=['world_fingerprint', 'updated_at'])

    summary = {
        'added_count': len(items_to_create),
        'removed_count': len(ineligible_student_ids),
        'dropped_overrides_count': dropped_overrides_count + invalid_overrides_dropped,
        'total_eligible': len(eligibility['eligible'])
    }

    record_audit_event(
        request=request,
        event_type='PROMOTION_DRAFT_REFRESHED',
        actor=actor,
        object_type='PromotionDraft',
        object_id=str(draft.id),
        metadata=summary
    )

    return summary


@transaction.atomic
def update_draft_item(draft, student, outcome, target_section=None, reason="", actor=None, request=None):
    """
    Updates an individual draft item atomically (Section 4.4):
    - Validates against business rules (2.2, 2.3)
    - WITHDRAW requires an override reason
    - Sets is_manual_override=True
    - Recalculates flag for the item
    - Writes AuditEvent
    """
    if draft.status != PromotionDraftStatus.OPEN:
        raise ValidationError("Only items in an OPEN draft can be modified.")

    try:
        item = PromotionDraftItem.objects.select_for_update().select_related(
            'student', 'source_enrollment__section__grade_level'
        ).get(draft=draft, student=student)
    except PromotionDraftItem.DoesNotExist:
        raise ValidationError("Student is not part of this promotion draft.")

    current_grade = item.source_enrollment.section.grade_level
    next_grade_map = get_next_grade_map()

    # Rule validations
    if outcome == PromotionOutcome.WITHDRAW:
        if not reason or not reason.strip():
            raise ValidationError("A reason is required when withdrawing a student.")
        target_section = None
        flag = PromotionDraftItemFlag.NONE

    elif outcome == PromotionOutcome.GRADUATE:
        if not current_grade.is_final_level:
            raise ValidationError(f"Graduation is only permitted for final grade levels. Current grade is {current_grade.name}.")
        target_section = None
        flag = PromotionDraftItemFlag.NONE

    elif outcome == PromotionOutcome.PROMOTE:
        if current_grade.is_final_level:
            raise ValidationError(f"Promotion is not permitted for final grade level {current_grade.name}.")
        next_grade = next_grade_map.get(current_grade.id)
        if not next_grade:
            raise ValidationError(f"No active next grade level exists for {current_grade.name}.")
        if target_section is None:
            flag = PromotionDraftItemFlag.OVERFLOW
        else:
            if target_section.academic_year_id != draft.target_year_id:
                raise ValidationError("Target section must belong to the target academic year.")
            if target_section.grade_level_id != next_grade.id:
                raise ValidationError(f"Target section must belong to next grade level '{next_grade.name}'.")
            if not target_section.is_active:
                raise ValidationError(f"Target section '{target_section.name}' is inactive.")
            flag = PromotionDraftItemFlag.NONE

    elif outcome == PromotionOutcome.REPEAT:
        if target_section is None:
            flag = PromotionDraftItemFlag.OVERFLOW
        else:
            if target_section.academic_year_id != draft.target_year_id:
                raise ValidationError("Target section must belong to the target academic year.")
            if target_section.grade_level_id != current_grade.id:
                raise ValidationError(f"Target section for repeaters must belong to current grade level '{current_grade.name}'.")
            if not target_section.is_active:
                raise ValidationError(f"Target section '{target_section.name}' is inactive.")
            flag = PromotionDraftItemFlag.NONE
    else:
        raise ValidationError(f"Invalid outcome '{outcome}'.")

    old_outcome = item.outcome
    old_section_id = str(item.target_section_id) if item.target_section_id else None

    item.outcome = outcome
    item.target_section = target_section
    item.is_manual_override = True
    item.override_reason = reason.strip() if reason else ''
    item.flag = flag
    item.save()

    record_audit_event(
        request=request,
        event_type='PROMOTION_ITEM_OVERRIDE',
        actor=actor,
        object_type='PromotionDraftItem',
        object_id=str(item.id),
        metadata={
            'draft_id': str(draft.id),
            'student_id': str(student.id),
            'old_outcome': old_outcome,
            'new_outcome': outcome,
            'old_section_id': old_section_id,
            'new_section_id': str(target_section.id) if target_section else None,
            'reason': reason
        }
    )

    return item


@transaction.atomic
def bulk_assign_section(draft, student_ids, section, actor, request=None):
    """
    Moves a selected group of students into one target section (Section 4.4).
    Validates that section belongs to target_year and is active, and outcomes match.
    """
    if draft.status != PromotionDraftStatus.OPEN:
        raise ValidationError("Only items in an OPEN draft can be modified.")

    if section.academic_year_id != draft.target_year_id:
        raise ValidationError("Section must belong to the draft target academic year.")

    if not section.is_active:
        raise ValidationError(f"Section '{section.name}' is inactive.")

    items = list(PromotionDraftItem.objects.filter(
        draft=draft,
        student_id__in=student_ids
    ).select_related('student', 'source_enrollment__section__grade_level'))

    next_grade_map = get_next_grade_map()

    for item in items:
        current_grade = item.source_enrollment.section.grade_level
        if item.outcome == PromotionOutcome.PROMOTE:
            next_grade = next_grade_map.get(current_grade.id)
            if not next_grade or next_grade.id != section.grade_level_id:
                raise ValidationError(
                    f"Student {item.student.get_full_name()} cannot be moved to {section.name} (wrong grade level)."
                )
        elif item.outcome == PromotionOutcome.REPEAT:
            if current_grade.id != section.grade_level_id:
                raise ValidationError(
                    f"Repeating student {item.student.get_full_name()} must stay in grade {current_grade.name}."
                )
        else:
            raise ValidationError(
                f"Student {item.student.get_full_name()} has outcome '{item.outcome}' and cannot be assigned to a section."
            )

        item.target_section = section
        item.is_manual_override = True
        item.flag = PromotionDraftItemFlag.NONE

    PromotionDraftItem.objects.bulk_update(items, ['target_section', 'is_manual_override', 'flag'])

    record_audit_event(
        request=request,
        event_type='PROMOTION_BULK_SECTION_ASSIGNMENT',
        actor=actor,
        object_type='PromotionDraft',
        object_id=str(draft.id),
        metadata={
            'section_id': str(section.id),
            'student_count': len(items)
        }
    )

    return len(items)


def validate_draft(draft):
    """
    Validates a promotion draft and returns a list of human-readable blocking problems (Section 4.5).
    Execution is refused while any blocking problems exist.
    """
    blocking_problems = []

    # 1. Target year already has an active run
    active_run = PromotionRun.objects.filter(
        source_year=draft.source_year,
        target_year=draft.target_year,
        is_rolled_back=False
    ).first()
    if active_run:
        blocking_problems.append(
            f"A promotion run has already been executed for academic years {draft.source_year.name} -> {draft.target_year.name}."
        )

    # 2. Year status checks
    if not draft.source_year.is_active:
        blocking_problems.append(f"Source academic year '{draft.source_year.name}' is inactive.")
    if not draft.target_year.is_active:
        blocking_problems.append(f"Target academic year '{draft.target_year.name}' is inactive.")

    # 3. Check items and student eligibility
    eligibility = compute_eligibility(draft.source_year, draft.target_year)
    eligible_student_ids = {e['student'].id for e in eligibility['eligible']}

    items = list(draft.items.select_related(
        'student', 'target_section__grade_level', 'source_enrollment__section__grade_level'
    ))

    next_grade_map = get_next_grade_map()
    section_assigned_counts = {}

    for item in items:
        student = item.student
        if student.id not in eligible_student_ids:
            blocking_problems.append(
                f"Student {student.get_full_name()} ({student.admission_number}) is no longer eligible."
            )
            continue

        current_grade = item.source_enrollment.section.grade_level

        if item.outcome == PromotionOutcome.PROMOTE:
            if current_grade.is_final_level:
                blocking_problems.append(
                    f"Student {student.get_full_name()} ({student.admission_number}): Promotion is not allowed for final grade {current_grade.name}."
                )
            if not item.target_section:
                if item.flag == PromotionDraftItemFlag.NO_SECTION_FOR_GRADE:
                    blocking_problems.append(
                        f"No active section available for next grade of {student.get_full_name()} in target year."
                    )
                else:
                    blocking_problems.append(
                        f"Student {student.get_full_name()} ({student.admission_number}) has no target section assigned (overflow)."
                    )
            else:
                sec = item.target_section
                section_assigned_counts[sec.id] = section_assigned_counts.get(sec.id, 0) + 1
                next_g = next_grade_map.get(current_grade.id)
                if not next_g or sec.grade_level_id != next_g.id or sec.academic_year_id != draft.target_year_id or not sec.is_active:
                    blocking_problems.append(
                        f"Student {student.get_full_name()} ({student.admission_number}): Section '{sec.name}' is invalid for promotion."
                    )

        elif item.outcome == PromotionOutcome.REPEAT:
            if not item.target_section:
                if item.flag == PromotionDraftItemFlag.NO_SECTION_FOR_GRADE:
                    blocking_problems.append(
                        f"No active section available for repeating grade {current_grade.name} in target year."
                    )
                else:
                    blocking_problems.append(
                        f"Repeating student {student.get_full_name()} ({student.admission_number}) has no target section assigned (overflow)."
                    )
            else:
                sec = item.target_section
                section_assigned_counts[sec.id] = section_assigned_counts.get(sec.id, 0) + 1
                if sec.grade_level_id != current_grade.id or sec.academic_year_id != draft.target_year_id or not sec.is_active:
                    blocking_problems.append(
                        f"Repeating student {student.get_full_name()} ({student.admission_number}): Section '{sec.name}' is invalid for repeat."
                    )

        elif item.outcome == PromotionOutcome.GRADUATE:
            if not current_grade.is_final_level:
                blocking_problems.append(
                    f"Student {student.get_full_name()} ({student.admission_number}): Graduation is only allowed for final grade levels."
                )

        elif item.outcome == PromotionOutcome.WITHDRAW:
            if not item.override_reason or not item.override_reason.strip():
                blocking_problems.append(
                    f"Student {student.get_full_name()} ({student.admission_number}): Withdrawn outcome requires an override reason."
                )

    # 4. Check section capacities
    if section_assigned_counts:
        sections = Section.objects.filter(id__in=section_assigned_counts.keys()).select_related('grade_level')
        already_enrolled = dict(
            Enrollment.objects.filter(
                section__in=sections,
                academic_year=draft.target_year,
                status=EnrollmentStatus.ENROLLED
            ).values('section_id').annotate(c=Count('id')).values_list('section_id', 'c')
        )
        for sec in sections:
            assigned = section_assigned_counts[sec.id]
            enrolled = already_enrolled.get(sec.id, 0)
            total = assigned + enrolled
            if total > sec.capacity:
                blocking_problems.append(
                    f"Section '{sec.name}' ({sec.grade_level.name}) exceeds capacity: {total} students assigned/enrolled for capacity of {sec.capacity}."
                )

    return blocking_problems


@transaction.atomic
def discard_promotion_draft(draft, actor, request=None):
    """
    Discards an open promotion draft (Section 4.8).
    Allowed for Admin and Head Teacher.
    """
    if not user_has_any_role(actor, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]):
        raise ValidationError("Only Admin or Head Teacher can discard a promotion draft.")

    if draft.status != PromotionDraftStatus.OPEN:
        raise ValidationError("Only OPEN drafts can be discarded.")

    draft.status = PromotionDraftStatus.DISCARDED
    draft.save(update_fields=['status', 'updated_at'])

    record_audit_event(
        request=request,
        event_type='PROMOTION_DRAFT_DISCARDED',
        actor=actor,
        object_type='PromotionDraft',
        object_id=str(draft.id),
        metadata={
            'source_year_id': str(draft.source_year_id),
            'target_year_id': str(draft.target_year_id)
        }
    )

    return draft


def get_source_enrollment_close_date(source_year):
    """
    Returns closing end_date for source year enrollments (Section 2.6):
    If source_year has already ended (end_date <= today), use source_year.end_date.
    Otherwise, use today's date.
    """
    today = timezone.now().date()
    return source_year.end_date if source_year.end_date <= today else today


def bulk_change_student_status(
    students,
    new_status,
    reason,
    actor,
    transition_family="NORMAL",
    request=None
):
    """
    Bulk-friendly internal function for status changes (Section 4.7):
    - Validates transitions using NORMAL or ROLLBACK transition family
    - Updates student statuses with simple_history tracking
    - Records StudentStatusChange rows
    - Returns a dict mapping student_id -> created StudentStatusChange row
    """
    if not students:
        return {}

    allowed_map = ROLLBACK_STATUS_TRANSITIONS if transition_family == "ROLLBACK" else ALLOWED_STATUS_TRANSITIONS

    status_changes = []
    students_to_update = []

    for student in students:
        old_status = student.status
        if old_status == new_status:
            continue

        allowed = allowed_map.get(old_status, [])
        if new_status not in allowed:
            raise ValidationError(
                f"Invalid {transition_family} status transition from {old_status} to {new_status} for student {student}."
            )

        student.status = new_status
        students_to_update.append(student)

        status_changes.append(
            StudentStatusChange(
                student=student,
                old_status=old_status,
                new_status=new_status,
                reason=reason,
                actor=actor
            )
        )

    if students_to_update:
        bulk_update_with_history(
            students_to_update,
            Student,
            ['status'],
            batch_size=1000,
            default_user=actor,
            default_change_reason=reason
        )

    if status_changes:
        created_changes = StudentStatusChange.objects.bulk_create(status_changes, batch_size=1000)
        return {c.student_id: c for c in created_changes}

    return {}


@transaction.atomic
def execute_promotion(draft_id, actor, request=None):
    """
    Executes a promotion draft in ONE atomic transaction (Section 4.6):
    a) Lock draft row with select_for_update; refuse if not OPEN (idempotency guard)
    b) Recompute world fingerprint; refuse if data changed since preview
    c) Lock target sections in deterministic id order, and students with select_for_update;
       re-validate everything under the locks
    d) Apply bulk operations only:
       - close source enrollments with simple_history
       - bulk create target enrollments with simple_history
       - update student statuses for GRADUATE and WITHDRAW with simple_history and StudentStatusChange
    e) Create PromotionRun and all PromotionRunItem rows, mark draft EXECUTED and link it,
       write AuditEvent
    f) Any exception rolls back everything atomically.
    Returns the created PromotionRun.
    """
    if not user_has_any_role(actor, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]):
        raise ValidationError("Only Admin or Head Teacher can execute student promotion.")

    # a) Lock draft row
    try:
        draft = PromotionDraft.objects.select_for_update().select_related(
            'source_year', 'target_year'
        ).get(id=draft_id)
    except PromotionDraft.DoesNotExist:
        raise ValidationError("Promotion draft not found.")

    if draft.status != PromotionDraftStatus.OPEN:
        if draft.status == PromotionDraftStatus.EXECUTED:
            raise ValidationError("This promotion draft has already been executed.")
        raise ValidationError(f"Cannot execute promotion draft in status {draft.status}.")

    # b) Recompute world fingerprint
    current_fingerprint = compute_world_fingerprint(draft.source_year, draft.target_year)
    if current_fingerprint != draft.world_fingerprint:
        raise ValidationError("Data changed since the preview was created. Please refresh the preview.")

    # c) Lock target sections in deterministic id order, and students
    items = list(draft.items.select_related(
        'student', 'target_section__grade_level', 'source_enrollment__section__grade_level'
    ))

    target_section_ids = sorted(list({
        item.target_section_id for item in items if item.target_section_id
    }))

    if target_section_ids:
        # Lock sections in deterministic order
        locked_sections = {
            s.id: s
            for s in Section.objects.select_for_update().filter(id__in=target_section_ids).order_by('id')
        }
    else:
        locked_sections = {}

    student_ids = sorted([item.student_id for item in items])
    locked_students = {
        s.id: s
        for s in Student.objects.select_for_update().filter(id__in=student_ids).order_by('id')
    }

    # Re-validate everything under the locks
    blocking_problems = validate_draft(draft)
    if blocking_problems:
        raise ValidationError(
            "Cannot execute promotion due to blocking problems:\n" + "\n".join(blocking_problems)
        )

    # d) Apply bulk operations
    close_end_date = get_source_enrollment_close_date(draft.source_year)
    run_reason = f"Yearly promotion {draft.source_year.name} -> {draft.target_year.name}"

    source_enrollments_to_update = []
    target_enrollments_to_create = []
    graduated_students = []
    withdrawn_students = []

    target_enrollment_student_map = {}

    promoted_count = 0
    repeated_count = 0
    graduated_count = 0
    withdrawn_count = 0

    item_prev_state = {}

    for item in items:
        student = locked_students[item.student_id]
        se = item.source_enrollment

        item_prev_state[item.student_id] = {
            'source_previous_status': se.status,
            'source_previous_end_date': se.end_date,
            'student_previous_status': student.status,
        }

        if item.outcome == PromotionOutcome.PROMOTE:
            promoted_count += 1
            se.status = EnrollmentStatus.COMPLETED
            se.end_date = close_end_date
            source_enrollments_to_update.append(se)

            target_en = Enrollment(
                student=student,
                academic_year=draft.target_year,
                section=item.target_section,
                status=EnrollmentStatus.ENROLLED,
                start_date=draft.target_year.start_date
            )
            target_enrollments_to_create.append(target_en)

        elif item.outcome == PromotionOutcome.REPEAT:
            repeated_count += 1
            se.status = EnrollmentStatus.REPEATED
            se.end_date = close_end_date
            source_enrollments_to_update.append(se)

            target_en = Enrollment(
                student=student,
                academic_year=draft.target_year,
                section=item.target_section,
                status=EnrollmentStatus.ENROLLED,
                start_date=draft.target_year.start_date
            )
            target_enrollments_to_create.append(target_en)

        elif item.outcome == PromotionOutcome.GRADUATE:
            graduated_count += 1
            se.status = EnrollmentStatus.COMPLETED
            se.end_date = close_end_date
            source_enrollments_to_update.append(se)
            graduated_students.append(student)

        elif item.outcome == PromotionOutcome.WITHDRAW:
            withdrawn_count += 1
            se.status = EnrollmentStatus.WITHDRAWN
            se.end_date = close_end_date
            source_enrollments_to_update.append(se)
            withdrawn_students.append(student)

    # 1. Bulk update source enrollments with history
    if source_enrollments_to_update:
        bulk_update_with_history(
            source_enrollments_to_update,
            Enrollment,
            ['status', 'end_date'],
            batch_size=1000,
            default_user=actor,
            default_change_reason=run_reason
        )

    # 2. Bulk create target enrollments with history
    if target_enrollments_to_create:
        created_target_enrollments = bulk_create_with_history(
            target_enrollments_to_create,
            Enrollment,
            batch_size=1000,
            default_user=actor,
            default_change_reason=run_reason
        )
        for en in created_target_enrollments:
            target_enrollment_student_map[en.student_id] = en

    # 3. Status changes for GRADUATE and WITHDRAW
    status_changes_map = {}
    if graduated_students:
        sc_grad = bulk_change_student_status(
            graduated_students,
            StudentStatus.GRADUATED,
            reason=run_reason,
            actor=actor,
            transition_family="NORMAL",
            request=request
        )
        status_changes_map.update(sc_grad)

    if withdrawn_students:
        sc_with = bulk_change_student_status(
            withdrawn_students,
            StudentStatus.WITHDRAWN,
            reason=run_reason,
            actor=actor,
            transition_family="NORMAL",
            request=request
        )
        status_changes_map.update(sc_with)

    # e) Create PromotionRun and PromotionRunItem rows
    run = PromotionRun.objects.create(
        source_year=draft.source_year,
        target_year=draft.target_year,
        executed_by=actor,
        status=PromotionRunStatus.COMPLETED,
        is_rolled_back=False,
        promoted_count=promoted_count,
        repeated_count=repeated_count,
        graduated_count=graduated_count,
        withdrawn_count=withdrawn_count,
        summary={
            'promoted': promoted_count,
            'repeated': repeated_count,
            'graduated': graduated_count,
            'withdrawn': withdrawn_count,
            'total_students': len(items),
            'draft_id': str(draft.id)
        }
    )

    run_items_to_create = []
    for item in items:
        sid = item.student_id
        student = locked_students[sid]
        prev = item_prev_state[sid]
        new_status = student.status

        run_items_to_create.append(
            PromotionRunItem(
                run=run,
                student=student,
                outcome=item.outcome,
                source_enrollment=item.source_enrollment,
                source_previous_status=prev['source_previous_status'],
                source_previous_end_date=prev['source_previous_end_date'],
                target_enrollment=target_enrollment_student_map.get(sid),
                student_previous_status=prev['student_previous_status'],
                student_new_status=new_status,
                status_change=status_changes_map.get(sid)
            )
        )

    PromotionRunItem.objects.bulk_create(run_items_to_create, batch_size=1000)

    # Record bulk StudentLifecycleEvent entries for complete governance traceability
    from apps.students.models import StudentLifecycleEvent, LifecycleActionType
    lifecycle_events_to_create = []
    action_map = {
        PromotionOutcome.PROMOTE: LifecycleActionType.PROMOTE,
        PromotionOutcome.REPEAT: LifecycleActionType.REPEAT,
        PromotionOutcome.GRADUATE: LifecycleActionType.GRADUATE,
        PromotionOutcome.WITHDRAW: LifecycleActionType.WITHDRAW,
    }
    for item in items:
        sid = item.student_id
        student = locked_students[sid]
        prev = item_prev_state[sid]
        target_en = target_enrollment_student_map.get(sid)
        lifecycle_events_to_create.append(
            StudentLifecycleEvent(
                student=student,
                action_type=action_map.get(item.outcome, LifecycleActionType.PROMOTE),
                effective_date=draft.target_year.start_date,
                reason=f"Bulk Year-End Promotion ({draft.source_year.name} -> {draft.target_year.name})",
                actor=actor,
                source_enrollment=item.source_enrollment,
                target_enrollment=target_en,
                source_section=item.source_enrollment.section if item.source_enrollment else None,
                target_section=item.target_section,
                old_status=prev['student_previous_status'],
                new_status=student.status,
                metadata={'promotion_run_id': str(run.id), 'draft_id': str(draft.id)}
            )
        )
    if lifecycle_events_to_create:
        StudentLifecycleEvent.objects.bulk_create(lifecycle_events_to_create, batch_size=1000)

    # Mark draft executed and link to run
    draft.status = PromotionDraftStatus.EXECUTED
    draft.executed_run = run
    draft.save(update_fields=['status', 'executed_run', 'updated_at'])

    # Write AuditEvent
    record_audit_event(
        request=request,
        event_type='PROMOTION_EXECUTED',
        actor=actor,
        object_type='PromotionRun',
        object_id=str(run.id),
        metadata={
            'source_year': draft.source_year.name,
            'target_year': draft.target_year.name,
            'promoted_count': promoted_count,
            'repeated_count': repeated_count,
            'graduated_count': graduated_count,
            'withdrawn_count': withdrawn_count,
            'draft_id': str(draft.id)
        }
    )

    return run


def check_run_conflicts(run):
    """
    Built-in conflict checks using PromotionRunItem (Section 5.4):
    Refuses if any student's current state differs from the state the run left them in:
    - Target enrollment status changed, cancelled, or deleted
    - Student status changed after the run
    - Source enrollment modified after the run
    Returns a list of human-readable conflict messages.
    """
    conflicts = []
    items = run.items.select_related('student', 'target_enrollment', 'source_enrollment')

    for item in items:
        student = item.student

        # 1. Target enrollment check
        if item.target_enrollment:
            te = item.target_enrollment
            if te.status != EnrollmentStatus.ENROLLED:
                conflicts.append(
                    f"Student {student.get_full_name()} ({student.admission_number}): Target enrollment status is now '{te.get_status_display()}' (expected Enrolled)."
                )

        # 2. Student status check
        if student.status != item.student_new_status:
            conflicts.append(
                f"Student {student.get_full_name()} ({student.admission_number}): Status changed from '{item.student_new_status}' to '{student.status}' after promotion."
            )

        # 3. Source enrollment check
        se = item.source_enrollment
        expected_source_status = (
            EnrollmentStatus.COMPLETED if item.outcome in [PromotionOutcome.PROMOTE, PromotionOutcome.GRADUATE]
            else EnrollmentStatus.REPEATED if item.outcome == PromotionOutcome.REPEAT
            else EnrollmentStatus.WITHDRAWN
        )
        if se.status != expected_source_status:
            conflicts.append(
                f"Student {student.get_full_name()} ({student.admission_number}): Source enrollment status was changed from '{expected_source_status}' to '{se.status}'."
            )

    return conflicts


def check_can_rollback_run(run):
    """
    Comprehensive rollback check combining rules 5.2, 5.3, and 5.4.
    Returns:
        (can_rollback: bool, errors: list[str])
    """
    errors = []

    # 1. Already rolled back
    if run.is_rolled_back or run.status == PromotionRunStatus.ROLLED_BACK:
        errors.append("This promotion run has already been rolled back.")
        return False, errors

    # 2. Most recent active run rule (Section 5.2)
    latest_active_run = PromotionRun.objects.filter(is_rolled_back=False).order_by('-executed_at').first()
    if not latest_active_run or latest_active_run.id != run.id:
        errors.append(
            f"Only the most recent active promotion run can be rolled back. "
            f"A newer run ({latest_active_run.source_year.name} -> {latest_active_run.target_year.name}) exists."
        )

    # 3. Registered rollback blockers (Section 5.3)
    from apps.students.services import can_rollback_promotion
    can_rb, blocker_reasons = can_rollback_promotion(run)
    if not can_rb:
        errors.extend(blocker_reasons)

    # 4. Built-in conflict checks (Section 5.4)
    conflicts = check_run_conflicts(run)
    if conflicts:
        errors.extend(conflicts)

    return (len(errors) == 0), errors


@transaction.atomic
def rollback_promotion(run_id_or_obj, actor, reason, request=None):
    """
    Rolls back a promotion run in ONE atomic transaction (Section 5):
    - Admin only; reason required
    - Only most recent non-rolled-back run
    - Runs all registered rollback blockers
    - Runs built-in conflict checks
    - Reopens source enrollments to previous status and end_date (with simple_history)
    - Sets target enrollments to CANCELLED (with simple_history)
    - Restores GRADUATED/WITHDRAWN students to ACTIVE using dedicated ROLLBACK transition (with simple_history)
    - Sets run to ROLLED_BACK with rolled_back_by/at/reason
    - Keeps draft EXECUTED
    - Writes AuditEvent
    Returns the rolled back PromotionRun.
    """
    if not user_has_any_role(actor, [RoleCode.ADMIN]):
        raise ValidationError("Only an Admin can rollback a promotion run.")

    if not reason or not reason.strip():
        raise ValidationError("A reason is required to rollback a promotion run.")

    run_id = run_id_or_obj.id if hasattr(run_id_or_obj, 'id') else run_id_or_obj
    try:
        run = PromotionRun.objects.select_for_update().select_related(
            'source_year', 'target_year'
        ).get(id=run_id)
    except PromotionRun.DoesNotExist:
        raise ValidationError("Promotion run not found.")

    can_rb, errors = check_can_rollback_run(run)
    if not can_rb:
        raise ValidationError(
            "Cannot rollback promotion run due to the following issues:\n" + "\n".join(errors)
        )

    items = list(run.items.select_related(
        'student', 'source_enrollment', 'target_enrollment'
    ))

    rollback_reason_text = f"Promotion Rollback ({run.source_year.name} -> {run.target_year.name}): {reason.strip()}"

    source_enrollments_to_restore = []
    target_enrollments_to_cancel = []
    students_to_restore = []

    for item in items:
        # a) Restore source enrollment
        se = item.source_enrollment
        se.status = item.source_previous_status
        se.end_date = item.source_previous_end_date
        source_enrollments_to_restore.append(se)

        # b) Cancel target enrollment
        if item.target_enrollment:
            te = item.target_enrollment
            te.status = EnrollmentStatus.CANCELLED
            target_enrollments_to_cancel.append(te)

        # c) Identify students needing status restoration (GRADUATED or WITHDRAWN -> ACTIVE)
        if item.student_new_status in [StudentStatus.GRADUATED, StudentStatus.WITHDRAWN]:
            students_to_restore.append(item.student)

    # Apply bulk update with history
    # Cancel target enrollments FIRST so the student never has two concurrent active enrollments
    if target_enrollments_to_cancel:
        bulk_update_with_history(
            target_enrollments_to_cancel,
            Enrollment,
            ['status'],
            batch_size=1000,
            default_user=actor,
            default_change_reason=rollback_reason_text
        )

    if source_enrollments_to_restore:
        bulk_update_with_history(
            source_enrollments_to_restore,
            Enrollment,
            ['status', 'end_date'],
            batch_size=1000,
            default_user=actor,
            default_change_reason=rollback_reason_text
        )

    if students_to_restore:
        bulk_change_student_status(
            students_to_restore,
            StudentStatus.ACTIVE,
            reason=rollback_reason_text,
            actor=actor,
            transition_family="ROLLBACK",
            request=request
        )

    # Update run
    run.status = PromotionRunStatus.ROLLED_BACK
    run.is_rolled_back = True
    run.rolled_back_by = actor
    run.rolled_back_at = timezone.now()
    run.rollback_reason = reason.strip()
    run.save(update_fields=[
        'status', 'is_rolled_back', 'rolled_back_by', 'rolled_back_at',
        'rollback_reason', 'updated_at'
    ])

    record_audit_event(
        request=request,
        event_type='PROMOTION_ROLLED_BACK',
        actor=actor,
        object_type='PromotionRun',
        object_id=str(run.id),
        metadata={
            'source_year': run.source_year.name,
            'target_year': run.target_year.name,
            'reason': reason.strip(),
            'promoted_count': run.promoted_count,
            'repeated_count': run.repeated_count,
            'graduated_count': run.graduated_count,
            'withdrawn_count': run.withdrawn_count
        }
    )

    return run


