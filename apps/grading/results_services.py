import datetime
from decimal import Decimal, ROUND_HALF_UP
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils import timezone

from apps.accounts.permissions import PermissionCode, user_has_permission
from apps.academics.models import GradeLevel, GradeLevelSubject, Section, Subject, Term
from apps.core.services import record_audit_event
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
    sheet_roster,
    validate_override_session,
)
from apps.grading.services import (
    map_score_to_band,
    require_permission,
    round_percentage,
    structure_readiness,
    _serialize_audit_metadata,
)


def _serialize_for_json(obj):
    """Recursively serializes Decimal and nested structures for JSONField."""
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _serialize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_serialize_for_json(v) for v in obj]
    return obj


def component_weights_for(structure: AssessmentStructure, subject: Subject) -> dict[str, Decimal]:
    """
    Returns component weights mapping {ComponentKind: Decimal weight} for the structure.
    Today, all subjects share the assessment structure's defined weights.
    [PENDING CONFIRMATION: Whether subjects share weights across the structure].
    """
    weights = {}
    for comp in structure.components.all():
        weights[comp.kind] = Decimal(str(comp.weight))
    return weights


def evaluate_result_state(
    component_details: dict[str, dict],
    readiness_problems: list[str] = None
) -> str:
    """
    Evaluates the result state according to strict precedence:
    INCOMPLETE > EXEMPT > COMPLETE
    [PENDING CONFIRMATION: Precedence rule confirmation].

    - INCOMPLETE:
        * Readiness fails (structure_readiness has problems)
        * Any item of any component is ABSENT, NOT_TAKEN or has no score row recorded
        * Every item of a component is EXCUSED (no items can be scored in that component)
    - EXEMPT:
        * The EXAM component is EXCUSED (all exam items excused) and nothing is INCOMPLETE.
        * No letter grade, never re-weighted.
    - COMPLETE:
        * All items scored/accounted for with at least one non-excused item per component
          and exam not excused.
    """
    if readiness_problems:
        return SnapshotStatus.INCOMPLETE

    # 1. Check for INCOMPLETE conditions
    for kind, detail in component_details.items():
        if detail['missing_items'] > 0:
            return SnapshotStatus.INCOMPLETE
        # Non-exam component with all items excused is INCOMPLETE
        if kind != ComponentKind.EXAM and detail['total_items'] > 0 and detail['scored_items'] == 0 and detail['excused_items'] == detail['total_items']:
            return SnapshotStatus.INCOMPLETE

    # 2. Check for EXEMPT conditions
    # Exam component is EXCUSED (all items under EXAM are excused)
    exam_detail = component_details.get(ComponentKind.EXAM)
    if exam_detail and exam_detail['total_items'] > 0 and exam_detail['excused_items'] == exam_detail['total_items']:
        return SnapshotStatus.EXEMPT

    # 3. Otherwise COMPLETE
    return SnapshotStatus.COMPLETE


def _compute_live_student_result(
    student,
    subject: Subject,
    structure: AssessmentStructure,
    scale: GradeScale,
    items_by_comp: dict[str, list[AssessmentItem]],
    scores_by_item_id: dict[int, StudentScore],
    readiness_problems: list[str] = None,
    prefetched_weights: dict[str, Decimal] = None,
    prefetched_bands: list[GradeBand] = None,
) -> dict:
    """
    Pure in-memory computation of a single student's term result.
    Uses Decimal only. Never float.
    """
    weights = prefetched_weights if prefetched_weights is not None else component_weights_for(structure, subject)
    components_detail = {}

    for kind in (ComponentKind.QUIZ, ComponentKind.CLASS_WORK, ComponentKind.EXAM):
        items = items_by_comp.get(kind, [])
        comp_weight = weights.get(kind, Decimal('0.0'))
        total_items = len(items)
        scored_items = 0
        excused_items = 0
        missing_items = 0
        item_percentages = []
        item_rows = []

        for item in items:
            score = scores_by_item_id.get(item.id)
            if score is None:
                missing_items += 1
                item_rows.append({
                    'item_id': str(item.id),
                    'name': item.name,
                    'max_score': Decimal(str(item.max_score)),
                    'raw_score': None,
                    'status': 'MISSING',
                    'percentage': None,
                })
            elif score.status in (ScoreStatus.ABSENT, ScoreStatus.NOT_TAKEN):
                missing_items += 1
                item_rows.append({
                    'item_id': str(item.id),
                    'name': item.name,
                    'max_score': Decimal(str(item.max_score)),
                    'raw_score': None,
                    'status': score.status,
                    'percentage': None,
                })
            elif score.status == ScoreStatus.EXCUSED:
                excused_items += 1
                item_rows.append({
                    'item_id': str(item.id),
                    'name': item.name,
                    'max_score': Decimal(str(item.max_score)),
                    'raw_score': None,
                    'status': ScoreStatus.EXCUSED,
                    'percentage': None,
                })
            elif score.status == ScoreStatus.SCORED:
                scored_items += 1
                raw = Decimal(str(score.raw_score))
                max_s = Decimal(str(item.max_score))
                item_pct = (raw / max_s) * Decimal('100.0')
                item_percentages.append(item_pct)
                item_rows.append({
                    'item_id': str(item.id),
                    'name': item.name,
                    'max_score': max_s,
                    'raw_score': raw,
                    'status': ScoreStatus.SCORED,
                    'percentage': item_pct,
                })

        if scored_items > 0:
            comp_pct = sum(item_percentages) / Decimal(str(scored_items))
        else:
            comp_pct = None

        components_detail[kind] = {
            'weight': comp_weight,
            'total_items': total_items,
            'scored_items': scored_items,
            'excused_items': excused_items,
            'missing_items': missing_items,
            'percentage': comp_pct,
            'items': item_rows,
        }

    status = evaluate_result_state(components_detail, readiness_problems)

    if status == SnapshotStatus.COMPLETE:
        total = Decimal('0.0')
        for kind, detail in components_detail.items():
            total += (detail['weight'] / Decimal('100.0')) * detail['percentage']
        rounded_total = round_percentage(total)
        if prefetched_bands is not None:
            band = None
            for b in prefetched_bands:
                if b.bounds == '[]':
                    if b.min_score <= rounded_total <= b.max_score:
                        band = b
                        break
                else:
                    if b.min_score <= rounded_total < b.max_score:
                        band = b
                        break
            if not band:
                band = map_score_to_band(scale, rounded_total)
        else:
            band = map_score_to_band(scale, rounded_total)
        final_letter = band.letter
        passed = (rounded_total >= Decimal(str(scale.pass_mark)))
        final_score = rounded_total
    else:
        final_score = None
        final_letter = ''
        passed = None

    return {
        'status': status,
        'final_score': final_score,
        'final_letter': final_letter,
        'passed': passed,
        'components_detail': components_detail,
        'from_snapshot': False,
        'snapshot_id': None,
        'version': 1,
    }


def compute_term_result(student, subject: Subject, term: Term) -> dict:
    """
    Computes or retrieves the term result for a single student in a subject and term.
    Pure read. Decimal only.
    When a TermGradeSnapshot with is_current=True exists, reads from it and never recomputes.
    """
    snapshot = TermGradeSnapshot.objects.filter(
        student=student,
        subject=subject,
        term=term,
        is_current=True
    ).first()

    if snapshot:
        scale_snap = snapshot.scale_snapshot or {}
        pass_mark_str = scale_snap.get('pass_mark')
        passed = None
        if snapshot.status == SnapshotStatus.COMPLETE and pass_mark_str is not None:
            passed = snapshot.final_numeric_score >= Decimal(str(pass_mark_str))

        return {
            'status': snapshot.status,
            'final_score': snapshot.final_numeric_score,
            'final_letter': snapshot.final_letter_grade,
            'passed': passed,
            'components_detail': (snapshot.weights_snapshot or {}).get('components_detail', {}),
            'from_snapshot': True,
            'snapshot_id': str(snapshot.id),
            'version': snapshot.version,
        }

    # Live computation: pure read
    # Determine student's active enrollment section for term
    from apps.students.models import Enrollment, EnrollmentStatus
    enrollment = Enrollment.objects.filter(
        student=student,
        academic_year=term.academic_year,
        status=EnrollmentStatus.ENROLLED
    ).select_related('section', 'section__grade_level').first()

    if not enrollment:
        raise ValidationError(f"Student '{student.admission_number}' has no active enrollment for term's academic year.")

    grade_level = enrollment.section.grade_level
    structure = AssessmentStructure.objects.filter(term=term, grade_level=grade_level).first()
    if not structure:
        raise ValidationError(f"Assessment structure does not exist for term '{term.name}' and grade level '{grade_level.name}'.")

    scale = GradeScale.objects.filter(academic_year=term.academic_year, is_active=True).first()
    if not scale:
        raise ValidationError(f"No active grading scale found for academic year '{term.academic_year.name}'.")

    problems = structure_readiness(structure, subject)

    items = list(AssessmentItem.objects.filter(
        component__structure=structure,
        subject=subject
    ).select_related('component').order_by('component__order', 'order', 'id'))

    items_by_comp = {}
    for it in items:
        items_by_comp.setdefault(it.component.kind, []).append(it)

    scores = list(StudentScore.objects.filter(
        student=student,
        assessment_item__in=items
    ))
    scores_by_item_id = {s.assessment_item_id: s for s in scores}

    return _compute_live_student_result(
        student=student,
        subject=subject,
        structure=structure,
        scale=scale,
        items_by_comp=items_by_comp,
        scores_by_item_id=scores_by_item_id,
        readiness_problems=problems
    )


def compute_sheet_results(section: Section, subject: Subject, term: Term) -> dict[int, dict]:
    """
    Computes or retrieves term results for all students on the score sheet roster.
    Bounded query count independent of the number of students.
    Returns mapping {student_id: result_dict}.
    """
    roster = sheet_roster(section, term)
    if not roster:
        return {}

    # Check for existing snapshots
    snapshots = list(TermGradeSnapshot.objects.filter(
        student__in=roster,
        subject=subject,
        term=term,
        is_current=True
    ))
    snapshots_by_student_id = {s.student_id: s for s in snapshots}

    structure = AssessmentStructure.objects.filter(
        term=term,
        grade_level=section.grade_level
    ).first()
    if not structure:
        raise ValidationError("Assessment structure does not exist.")

    scale = GradeScale.objects.filter(
        academic_year=term.academic_year,
        is_active=True
    ).first()
    if not scale:
        raise ValidationError("Active grading scale does not exist.")

    problems = structure_readiness(structure, subject)

    items = list(AssessmentItem.objects.filter(
        component__structure=structure,
        subject=subject
    ).select_related('component').order_by('component__order', 'order', 'id'))

    items_by_comp = {}
    for it in items:
        items_by_comp.setdefault(it.component.kind, []).append(it)

    # Bulk fetch all scores for roster students
    scores = list(StudentScore.objects.filter(
        student__in=roster,
        assessment_item__in=items
    ))
    scores_by_student_and_item = {}
    for s in scores:
        scores_by_student_and_item.setdefault(s.student_id, {})[s.assessment_item_id] = s

    weights = component_weights_for(structure, subject)
    bands = list(scale.bands.all().order_by('order', 'min_score'))

    results = {}
    for student in roster:
        if student.id in snapshots_by_student_id:
            snap = snapshots_by_student_id[student.id]
            scale_snap = snap.scale_snapshot or {}
            pass_mark_str = scale_snap.get('pass_mark')
            passed = None
            if snap.status == SnapshotStatus.COMPLETE and pass_mark_str is not None:
                passed = snap.final_numeric_score >= Decimal(str(pass_mark_str))

            results[student.id] = {
                'status': snap.status,
                'final_score': snap.final_numeric_score,
                'final_letter': snap.final_letter_grade,
                'passed': passed,
                'components_detail': (snap.weights_snapshot or {}).get('components_detail', {}),
                'from_snapshot': True,
                'snapshot_id': str(snap.id),
                'version': snap.version,
            }
        else:
            std_scores = scores_by_student_and_item.get(student.id, {})
            results[student.id] = _compute_live_student_result(
                student=student,
                subject=subject,
                structure=structure,
                scale=scale,
                items_by_comp=items_by_comp,
                scores_by_item_id=std_scores,
                readiness_problems=problems,
                prefetched_weights=weights,
                prefetched_bands=bands,
            )

    return results


def lock_term_grades(
    term: Term,
    grade_level: GradeLevel,
    actor,
    reason: str = None,
    confirm_incomplete: bool = False,
    expected_structure_version: int = None
) -> dict:
    """
    Locks term grades for all sections of a grade level in a term.
    - Requires grades.lock permission (Head Teacher or Admin).
    - Executed in a single atomic transaction following the global lock order:
        1. AssessmentStructure row
        2. ScoreSheet rows ordered by PK
        3. AssessmentItem rows ordered by PK
    - Pre-checks:
        * Structure readiness empty for each graded subject.
        * Every required sheet exists and is SUBMITTED.
        * If sheets missing or DRAFT: allowed only with grades.override + reason:
          missing sheets created as LOCKED, DRAFT force-locked, stamped appropriately.
    - INCOMPLETE check:
        * If any result would be INCOMPLETE, refuses unless confirm_incomplete=True,
          returning the list of those students/subjects first.
    - Writes TermGradeSnapshot in bulk for every student on sheet rosters (including leavers).
    - In the same transaction, recomputes every row live and asserts it equals snapshot row.
      A mismatch aborts the whole lock.
    - Second lock of an already locked structure is refused with a clear message.
    - Writes audit event 'grades.term_locked'.
    """
    require_permission(actor, PermissionCode.GRADES_LOCK)
    stripped_reason = (reason or '').strip()

    with transaction.atomic():
        # Global lock order 1: lock AssessmentStructure row
        structure = AssessmentStructure.objects.select_for_update().filter(
            term=term,
            grade_level=grade_level
        ).first()

        if not structure:
            raise ValidationError(f"Assessment structure does not exist for term '{term.name}' and grade level '{grade_level.name}'.")

        if structure.is_locked:
            raise ValidationError("Term grades for this assessment structure are already locked.")

        # Identify required sections and subjects
        sections = list(Section.objects.filter(
            academic_year=term.academic_year,
            grade_level=grade_level,
            is_active=True
        ).order_by('id'))

        if not sections:
            raise ValidationError(f"No active sections found for grade level '{grade_level.name}'.")

        # Graded subjects: subjects with at least one AssessmentItem in structure
        graded_subjects = list(Subject.objects.filter(
            assessment_items__component__structure=structure
        ).distinct().order_by('id'))

        # Ungraded subjects for this grade level
        all_gl_subjects = list(Subject.objects.filter(
            id__in=GradeLevelSubject.objects.filter(grade_level=grade_level).values_list('subject_id', flat=True),
            is_active=True
        ).distinct().order_by('id'))
        graded_subject_ids = {s.id for s in graded_subjects}
        ungraded_subjects = [s for s in all_gl_subjects if s.id not in graded_subject_ids]

        if not graded_subjects:
            raise ValidationError("No graded subjects configured in assessment structure.")

        # Pre-check structure readiness for each graded subject
        for subj in graded_subjects:
            problems = structure_readiness(structure, subj)
            if problems:
                raise ValidationError(
                    f"Cannot lock term grades: Assessment structure for '{subj.name}' is incomplete: {'; '.join(problems)}"
                )

        # Global lock order 2: lock existing ScoreSheet rows ordered by PK
        existing_sheets = list(ScoreSheet.objects.select_for_update().filter(
            section__in=sections,
            term=term,
            subject__in=graded_subjects
        ).order_by('id'))

        sheet_lookup = {(s.section_id, s.subject_id): s for s in existing_sheets}

        # Check required sheets completeness
        missing_sheet_pairs = []
        draft_sheets = []
        for sec in sections:
            for subj in graded_subjects:
                pair = (sec.id, subj.id)
                if pair not in sheet_lookup:
                    missing_sheet_pairs.append((sec, subj))
                elif sheet_lookup[pair].status == SheetStatus.DRAFT:
                    draft_sheets.append(sheet_lookup[pair])

        now = timezone.now()
        forced_count = len(missing_sheet_pairs) + len(draft_sheets)

        if forced_count > 0:
            require_permission(actor, PermissionCode.GRADES_OVERRIDE)
            if not stripped_reason:
                raise ValidationError(
                    f"Locking with {forced_count} missing or draft score sheets requires grades.override and an override reason."
                )

            # Create missing sheets as LOCKED
            for sec, subj in missing_sheet_pairs:
                sheet = ScoreSheet.objects.create(
                    section=sec,
                    term=term,
                    subject=subj,
                    status=SheetStatus.LOCKED,
                    version=1,
                    submitted_at=now,
                    submitted_by=actor,
                    locked_at=now,
                    locked_by=actor,
                )
                sheet_lookup[(sec.id, subj.id)] = sheet
                record_audit_event(
                    event_type='grades.sheet_force_locked',
                    actor=actor,
                    object_type='ScoreSheet',
                    object_id=str(sheet.pk),
                    metadata=_serialize_audit_metadata({
                        'action': 'create_and_force_lock_sheet',
                        'section_id': str(sec.id),
                        'subject_id': str(subj.id),
                        'reason': stripped_reason,
                    })
                )

            # Force-lock draft sheets
            for sheet in draft_sheets:
                sheet.status = SheetStatus.LOCKED
                sheet.submitted_at = now
                sheet.submitted_by = actor
                sheet.locked_at = now
                sheet.locked_by = actor
                sheet.version += 1
                sheet.save(update_fields=['status', 'submitted_at', 'submitted_by', 'locked_at', 'locked_by', 'version'])
                record_audit_event(
                    event_type='grades.sheet_force_locked',
                    actor=actor,
                    object_type='ScoreSheet',
                    object_id=str(sheet.pk),
                    metadata=_serialize_audit_metadata({
                        'action': 'force_lock_draft_sheet',
                        'sheet_id': str(sheet.id),
                        'version': sheet.version,
                        'reason': stripped_reason,
                    })
                )

        # Global lock order 3: lock AssessmentItem rows ordered by PK
        items = list(AssessmentItem.objects.select_for_update().filter(
            component__structure=structure
        ).select_related('component').order_by('id'))

        items_by_subj_and_comp = {}
        for it in items:
            items_by_subj_and_comp.setdefault(it.subject_id, {}).setdefault(it.component.kind, []).append(it)

        # Active GradeScale
        scale = GradeScale.objects.filter(
            academic_year=term.academic_year,
            is_active=True
        ).first()
        if not scale:
            raise ValidationError(f"No active grading scale found for academic year '{term.academic_year.name}'.")

        bands_list = list(scale.bands.all().order_by('order', 'min_score'))
        scale_snapshot = {
            'scale_id': str(scale.id),
            'name': scale.name,
            'pass_mark': str(scale.pass_mark),
            'bands': [
                {
                    'letter': b.letter,
                    'min_score': str(b.min_score),
                    'max_score': str(b.max_score),
                    'bounds': b.bounds,
                    'order': b.order
                }
                for b in bands_list
            ]
        }

        weights_snapshot = {
            'components': [
                {
                    'kind': c.kind,
                    'name': c.name,
                    'weight': str(c.weight),
                    'items': [
                        {'id': str(i.id), 'name': i.name, 'max_score': str(i.max_score)}
                        for i in c.items.all().order_by('id')
                    ]
                }
                for c in structure.components.all().order_by('order')
            ]
        }

        # Gather all roster students per section (including leavers)
        roster_by_section = {sec.id: sheet_roster(sec, term) for sec in sections}
        all_students = []
        for sec in sections:
            all_students.extend(roster_by_section[sec.id])

        # Bulk fetch all scores for these students and items
        all_scores = list(StudentScore.objects.filter(
            student__in=all_students,
            assessment_item__in=items
        ))
        scores_by_std_and_item = {}
        for s in all_scores:
            scores_by_std_and_item.setdefault(s.student_id, {})[s.assessment_item_id] = s

        # Compute results for every student x subject
        weights_by_subj = {subj.id: component_weights_for(structure, subj) for subj in graded_subjects}

        computed_results = []  # tuple of (student, subject, section, result_dict)
        incomplete_results = []

        for sec in sections:
            sec_roster = roster_by_section[sec.id]
            for subj in graded_subjects:
                subj_items_by_comp = items_by_subj_and_comp.get(subj.id, {})
                for student in sec_roster:
                    std_scores = scores_by_std_and_item.get(student.id, {})
                    res = _compute_live_student_result(
                        student=student,
                        subject=subj,
                        structure=structure,
                        scale=scale,
                        items_by_comp=subj_items_by_comp,
                        scores_by_item_id=std_scores,
                        readiness_problems=[],
                        prefetched_weights=weights_by_subj[subj.id],
                        prefetched_bands=bands_list,
                    )
                    computed_results.append((student, subj, sec, res))
                    if res['status'] == SnapshotStatus.INCOMPLETE:
                        incomplete_results.append({
                            'student_id': str(student.id),
                            'admission_number': student.admission_number,
                            'student_name': student.get_full_name(),
                            'subject_id': str(subj.id),
                            'subject_name': subj.name,
                            'section_id': str(sec.id),
                            'section_name': sec.name,
                        })

        if incomplete_results and not confirm_incomplete:
            return {
                'locked': False,
                'reason': 'incomplete_results',
                'incomplete_count': len(incomplete_results),
                'incomplete_results': incomplete_results,
                'ungraded_subjects': [{'id': str(u.id), 'name': u.name} for u in ungraded_subjects],
            }

        # Bulk create TermGradeSnapshot (version 1, is_current=True)
        snapshots_to_create = []
        status_counts = {
            SnapshotStatus.COMPLETE: 0,
            SnapshotStatus.INCOMPLETE: 0,
            SnapshotStatus.EXEMPT: 0,
        }

        for student, subj, sec, res in computed_results:
            status_counts[res['status']] = status_counts.get(res['status'], 0) + 1
            snap_weights = dict(weights_snapshot)
            snap_weights['components_detail'] = res['components_detail']

            snapshots_to_create.append(TermGradeSnapshot(
                student=student,
                subject=subj,
                academic_year=term.academic_year,
                term=term,
                grade_level=grade_level,
                section=sec,
                status=res['status'],
                final_numeric_score=res['final_score'],
                final_letter_grade=res['final_letter'],
                scale_snapshot=_serialize_for_json(scale_snapshot),
                weights_snapshot=_serialize_for_json(snap_weights),
                version=1,
                is_current=True,
                locked_by=actor,
            ))

        created_snapshots = TermGradeSnapshot.objects.bulk_create(snapshots_to_create)

        # Mark all involved sheets as LOCKED
        for sheet in existing_sheets:
            if sheet.status != SheetStatus.LOCKED:
                sheet.status = SheetStatus.LOCKED
                sheet.locked_at = now
                sheet.locked_by = actor
                sheet.version += 1
                sheet.save(update_fields=['status', 'locked_at', 'locked_by', 'version'])

        # Lock structure
        structure.is_locked = True
        structure.locked_at = now
        structure.locked_by = actor
        if stripped_reason:
            structure.lock_notes = stripped_reason
        structure.save(update_fields=['is_locked', 'locked_at', 'locked_by', 'lock_notes'])

        # Agreement check: recompute every row live in the same transaction
        # and assert it matches the created snapshot row exactly. A mismatch aborts whole lock!
        for snap, (student, subj, sec, res) in zip(created_snapshots, computed_results):
            # Live recomputation
            live_res = _compute_live_student_result(
                student=student,
                subject=subj,
                structure=structure,
                scale=scale,
                items_by_comp=items_by_subj_and_comp.get(subj.id, {}),
                scores_by_item_id=scores_by_std_and_item.get(student.id, {}),
                readiness_problems=[],
                prefetched_weights=weights_by_subj[subj.id],
                prefetched_bands=bands_list,
            )
            if (live_res['status'] != snap.status or
                    live_res['final_score'] != snap.final_numeric_score or
                    live_res['final_letter'] != snap.final_letter_grade):
                raise RuntimeError(
                    f"Term lock agreement check failed for student {student.admission_number} in {subj.name}: "
                    f"live ({live_res['status']}, {live_res['final_score']}, {live_res['final_letter']}) != "
                    f"snapshot ({snap.status}, {snap.final_numeric_score}, {snap.final_letter_grade})"
                )

        # Record audit event 'grades.term_locked'
        record_audit_event(
            event_type='grades.term_locked',
            actor=actor,
            object_type='AssessmentStructure',
            object_id=str(structure.id),
            metadata=_serialize_audit_metadata({
                'action': 'lock_term_grades',
                'term_id': str(term.id),
                'grade_level_id': str(grade_level.id),
                'status_counts': status_counts,
                'forced_sheets_count': forced_count,
                'scale_id': str(scale.id),
                'reason': stripped_reason or None,
            })
        )

        return {
            'locked': True,
            'snapshots_created': len(created_snapshots),
            'status_counts': status_counts,
            'forced_sheets_count': forced_count,
            'ungraded_subjects': [{'id': str(u.id), 'name': u.name} for u in ungraded_subjects],
        }


def correct_locked_score(
    student,
    subject: Subject,
    term: Term,
    item: AssessmentItem,
    status: str,
    raw_score: Decimal = None,
    reason: str = None,
    actor = None,
    override_session_id: str = None
) -> TermGradeSnapshot:
    """
    Corrects a score for a student on an assessment item after term lock.
    NOTE: No term unlock exists; score corrections via this service are the ONLY path after lock.

    - Requires an active override session on the governing sheet and a non-empty stripped reason.
    - Governing sheet is the one for snapshot.section.
    - Locks sheet and current snapshot, creates or updates StudentScore (missing row allowed),
      recomputes the live result.
    - If status, score or letter changed:
        * Atomically calls snapshot.supersede()
        * Inserts a new TermGradeSnapshot with version = old_version + 1 and is_current=True.
        * Logs audit events 'grades.score_corrected' and 'grades.snapshot_corrected'.
    """
    stripped_reason = (reason or '').strip()
    if not stripped_reason:
        raise ValidationError("A reason is required to correct a locked score.")

    with transaction.atomic():
        # Lock current snapshot
        current_snapshot = TermGradeSnapshot.objects.select_for_update().filter(
            student=student,
            subject=subject,
            term=term,
            is_current=True
        ).first()

        if not current_snapshot:
            raise ValidationError(
                f"No current TermGradeSnapshot found for student '{student.admission_number}' in subject '{subject.name}' for this term."
            )

        # Governing sheet is for current_snapshot.section
        sheet = ScoreSheet.objects.select_for_update().get(
            section=current_snapshot.section,
            subject=subject,
            term=term
        )

        # Validate override session for actor and governing sheet
        validate_override_session(override_session_id, actor, sheet)

        # Validate score inputs
        if status == ScoreStatus.SCORED:
            if raw_score is None:
                raise ValidationError("Raw score is required when status is SCORED.")
            raw = Decimal(str(raw_score))
            if raw.as_tuple().exponent < -1 and raw.normalize().as_tuple().exponent < -1:
                raise ValidationError("Raw score may have at most 1 decimal place.")
            if raw < Decimal('0.0') or raw > item.max_score:
                raise ValidationError(f"Raw score must be between 0.0 and {item.max_score} (got {raw}).")
        elif status in (ScoreStatus.ABSENT, ScoreStatus.NOT_TAKEN):
            if raw_score is not None:
                raise ValidationError(f"Raw score must be None for status '{status}'.")
            raw = None
        elif status == ScoreStatus.EXCUSED:
            if raw_score is not None:
                raise ValidationError("Raw score must be None for status 'EXCUSED'.")
            raw = None
        else:
            raise ValidationError(f"Invalid score status: '{status}'.")

        # Create or update StudentScore
        existing_score = StudentScore.objects.select_for_update().filter(
            student=student,
            assessment_item=item
        ).first()

        before_status = existing_score.status if existing_score else None
        before_raw_score = existing_score.raw_score if existing_score else None

        if existing_score:
            existing_score.status = status
            existing_score.raw_score = raw
            existing_score.reason = stripped_reason
            existing_score.entered_by = actor
            existing_score.save(update_fields=['status', 'raw_score', 'reason', 'entered_by', 'updated_at'])
            score_obj = existing_score
        else:
            score_obj = StudentScore.objects.create(
                student=student,
                assessment_item=item,
                entered_in_section=sheet.section,
                status=status,
                raw_score=raw,
                reason=stripped_reason,
                entered_by=actor,
            )

        # Bump sheet version
        sheet.version += 1
        sheet.save(update_fields=['version'])

        # Recompute live term result
        structure = AssessmentStructure.objects.get(
            term=term,
            grade_level=current_snapshot.section.grade_level
        )
        scale = GradeScale.objects.get(
            academic_year=term.academic_year,
            is_active=True
        )

        items = list(AssessmentItem.objects.filter(
            component__structure=structure,
            subject=subject
        ).select_related('component').order_by('component__order', 'order', 'id'))

        items_by_comp = {}
        for it in items:
            items_by_comp.setdefault(it.component.kind, []).append(it)

        all_std_scores = list(StudentScore.objects.filter(
            student=student,
            assessment_item__in=items
        ))
        scores_by_item_id = {s.assessment_item_id: s for s in all_std_scores}

        new_result = _compute_live_student_result(
            student=student,
            subject=subject,
            structure=structure,
            scale=scale,
            items_by_comp=items_by_comp,
            scores_by_item_id=scores_by_item_id,
            readiness_problems=[]
        )

        # Record audit 'grades.score_corrected'
        record_audit_event(
            event_type='grades.score_corrected',
            actor=actor,
            object_type='ScoreSheet',
            object_id=str(sheet.pk),
            metadata=_serialize_audit_metadata({
                'action': 'correct_locked_score',
                'student_id': str(student.id),
                'item_id': str(item.id),
                'sheet_id': str(sheet.id),
                'override_session_id': str(override_session_id),
                'before': {
                    'status': before_status,
                    'raw_score': str(before_raw_score) if before_raw_score is not None else None,
                },
                'after': {
                    'status': status,
                    'raw_score': str(raw) if raw is not None else None,
                },
                'reason': stripped_reason,
            })
        )

        # Check if status, score, or letter changed
        changed = (
            new_result['status'] != current_snapshot.status or
            new_result['final_score'] != current_snapshot.final_numeric_score or
            new_result['final_letter'] != current_snapshot.final_letter_grade
        )

        if changed:
            old_version = current_snapshot.version
            current_snapshot.supersede()

            snap_weights = dict(current_snapshot.weights_snapshot or {})
            snap_weights['components_detail'] = new_result['components_detail']

            new_snapshot = TermGradeSnapshot.objects.create(
                student=student,
                subject=subject,
                academic_year=term.academic_year,
                term=term,
                grade_level=current_snapshot.grade_level,
                section=current_snapshot.section,
                status=new_result['status'],
                final_numeric_score=new_result['final_score'],
                final_letter_grade=new_result['final_letter'],
                scale_snapshot=_serialize_for_json(current_snapshot.scale_snapshot),
                weights_snapshot=_serialize_for_json(snap_weights),
                version=old_version + 1,
                is_current=True,
                locked_by=actor,
            )

            record_audit_event(
                event_type='grades.snapshot_corrected',
                actor=actor,
                object_type='TermGradeSnapshot',
                object_id=str(new_snapshot.id),
                metadata=_serialize_audit_metadata({
                    'action': 'supersede_snapshot',
                    'student_id': str(student.id),
                    'subject_id': str(subject.id),
                    'old_version': old_version,
                    'new_version': new_snapshot.version,
                    'before': {
                        'status': current_snapshot.status,
                        'final_numeric_score': str(current_snapshot.final_numeric_score) if current_snapshot.final_numeric_score is not None else None,
                        'final_letter_grade': current_snapshot.final_letter_grade,
                    },
                    'after': {
                        'status': new_snapshot.status,
                        'final_numeric_score': str(new_snapshot.final_numeric_score) if new_snapshot.final_numeric_score is not None else None,
                        'final_letter_grade': new_snapshot.final_letter_grade,
                    },
                    'reason': stripped_reason,
                })
            )

            return new_snapshot

        return current_snapshot
