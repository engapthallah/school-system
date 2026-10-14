from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q

from apps.accounts.permissions import PermissionCode, user_has_permission
from apps.academics.models import GradeLevelSubject
from apps.core.services import record_audit_event
from apps.grading.models import (
    GradeScale,
    GradeBand,
    AssessmentStructure,
    AssessmentComponent,
    AssessmentItem,
    ComponentKind,
    StudentScore,
    TermGradeSnapshot,
)


def _serialize_audit_metadata(data):
    """Recursively serializes Decimals to strings for JSONField storage."""
    if isinstance(data, Decimal):
        return str(data)
    if isinstance(data, dict):
        return {k: _serialize_audit_metadata(v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [_serialize_audit_metadata(v) for v in data]
    return data


def round_percentage(value) -> Decimal:
    """
    Rounds a numeric percentage value to 1 decimal place using ROUND_HALF_UP.
    Rejects NaN, infinite, None, or out-of-range values (< 0.0 or > 100.0).
    """
    if value is None:
        raise ValueError("Score cannot be None.")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, TypeError):
        raise ValueError(f"Invalid numeric score: {value}")

    if dec.is_nan() or dec.is_infinite():
        raise ValueError("Score cannot be NaN or infinite.")

    if dec < Decimal('0.0') or dec > Decimal('100.0'):
        raise ValueError(f"Score {dec} is out of bounds [0.0, 100.0].")

    return dec.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)


def map_score_to_band(scale: GradeScale, rounded_score: Decimal) -> GradeBand:
    """
    Maps a rounded score [0.0, 100.0] to a GradeBand on the given GradeScale
    using band data and mathematical interval bounds ('[)' and '[]').
    Raises a ValueError if rounded_score is outside [0.0, 100.0] or falls into a gap.
    """
    if rounded_score < Decimal('0.0') or rounded_score > Decimal('100.0'):
        raise ValueError(f"Score {rounded_score} is outside valid score range [0.0, 100.0].")

    bands = list(scale.bands.all().order_by('order', 'min_score'))
    for band in bands:
        if band.bounds == '[]':
            if band.min_score <= rounded_score <= band.max_score:
                return band
        else:  # '[)'
            if band.min_score <= rounded_score < band.max_score:
                return band

    raise ValueError(
        f"Score {rounded_score} does not match any grade band in scale '{scale.name}' "
        f"(gap in scale configuration)."
    )


def is_grading_scale_locked(academic_year) -> bool:
    """
    A grading scale's bands and pass mark are editable until the first term lock
    of that academic year: defined as any AssessmentStructure with is_locked=True
    or any TermGradeSnapshot existing for that year.
    """
    return (
        AssessmentStructure.objects.filter(academic_year=academic_year, is_locked=True).exists() or
        TermGradeSnapshot.objects.filter(academic_year=academic_year).exists()
    )


def require_permission(actor, permission_code: str, message: str = None):
    """Enforces that the actor has the specified permission code."""
    if not user_has_permission(actor, permission_code):
        raise PermissionDenied(
            message or f"User lacks required permission '{permission_code}'."
        )


def replace_scale_bands(scale: GradeScale, bands: list[dict], actor, reason: str = None) -> GradeScale:
    """
    Atomically validates and replaces all bands of a GradeScale.
    Acquires select_for_update() on the scale row.
    Enforces contiguous coverage from 0.0 to 100.0 with only the top band having bounds '[]'.
    Writes audit trail to core.AuditEvent.
    """
    reason = (reason or '').strip()

    with transaction.atomic():
        scale = GradeScale.objects.select_for_update().get(pk=scale.pk)
        locked = is_grading_scale_locked(scale.academic_year)

        if locked:
            require_permission(actor, PermissionCode.GRADES_OVERRIDE)
            if not reason:
                raise ValidationError("An override reason is required to modify grade bands after term lock.")
        else:
            require_permission(actor, PermissionCode.GRADES_CONFIGURE)

        if not bands:
            raise ValidationError("At least one grade band is required.")

        if not (Decimal('0.0') <= scale.pass_mark <= Decimal('100.0')):
            raise ValidationError("Pass mark must be between 0.0 and 100.0.")

        # Sort bands by order / min_score
        sorted_bands = sorted(bands, key=lambda b: (b.get('order', 0), b['min_score']))

        # Letters uniqueness
        letters = [b['letter'] for b in sorted_bands]
        if len(letters) != len(set(letters)):
            raise ValidationError("Grade band letters must be unique.")

        # Orders uniqueness
        orders = [b['order'] for b in sorted_bands]
        if len(orders) != len(set(orders)):
            raise ValidationError("Grade band order values must be unique and consistent.")

        # Boundary and continuity checks
        first_band = sorted_bands[0]
        last_band = sorted_bands[-1]

        if Decimal(str(first_band['min_score'])) != Decimal('0.0'):
            raise ValidationError("The lowest grade band must start at min_score 0.0.")

        if Decimal(str(last_band['max_score'])) != Decimal('100.0'):
            raise ValidationError("The highest grade band must end at max_score 100.0.")

        if last_band.get('bounds', '[]') != '[]':
            raise ValidationError("The highest grade band must have inclusive upper bounds '[]'.")

        for idx, b in enumerate(sorted_bands[:-1]):
            next_b = sorted_bands[idx + 1]
            if b.get('bounds', '[)') != '[)':
                raise ValidationError(f"Grade band '{b['letter']}' must have bounds '[)'.")
            if Decimal(str(b['max_score'])) != Decimal(str(next_b['min_score'])):
                raise ValidationError(
                    f"Gap or overlap detected: band '{b['letter']}' max_score ({b['max_score']}) "
                    f"does not equal next band '{next_b['letter']}' min_score ({next_b['min_score']})."
                )

        # Snapshot before state for audit
        before_bands = list(
            scale.bands.values('letter', 'min_score', 'max_score', 'bounds', 'order')
        )

        # Replace bands in DB
        GradeBand.objects.filter(scale=scale).delete()
        new_band_objs = [
            GradeBand(
                scale=scale,
                letter=b['letter'],
                min_score=Decimal(str(b['min_score'])),
                max_score=Decimal(str(b['max_score'])),
                bounds=b.get('bounds', '[)' if idx < len(sorted_bands) - 1 else '[]'),
                order=b['order'],
            )
            for idx, b in enumerate(sorted_bands)
        ]
        GradeBand.objects.bulk_create(new_band_objs)

        after_bands = list(
            scale.bands.values('letter', 'min_score', 'max_score', 'bounds', 'order')
        )

        event_type = 'grades.setup_modified' if locked else 'grades.scale_saved'
        record_audit_event(
            event_type=event_type,
            actor=actor,
            object_type='GradeScale',
            object_id=str(scale.pk),
            metadata=_serialize_audit_metadata({
                'action': 'replace_scale_bands',
                'before': before_bands,
                'after': after_bands,
                'reason': reason,
            })
        )

    return scale


def activate_scale(scale: GradeScale, actor, reason: str = None) -> GradeScale:
    """
    Activates a GradeScale within its academic year.
    Deactivates any other active scale for that academic year in the same transaction
    to comply with unique_active_grade_scale_per_year partial index.
    """
    reason = (reason or '').strip()

    with transaction.atomic():
        scale = GradeScale.objects.select_for_update().get(pk=scale.pk)
        locked = is_grading_scale_locked(scale.academic_year)

        if locked:
            require_permission(actor, PermissionCode.GRADES_OVERRIDE)
            if not reason:
                raise ValidationError("An override reason is required to activate a scale after term lock.")
        else:
            require_permission(actor, PermissionCode.GRADES_CONFIGURE)

        # Deactivate existing active scale for year
        GradeScale.objects.select_for_update().filter(
            academic_year=scale.academic_year,
            is_active=True
        ).exclude(pk=scale.pk).update(is_active=False)

        scale.is_active = True
        scale.save(update_fields=['is_active'])

        event_type = 'grades.setup_modified' if locked else 'grades.scale_activated'
        record_audit_event(
            event_type=event_type,
            actor=actor,
            object_type='GradeScale',
            object_id=str(scale.pk),
            metadata=_serialize_audit_metadata({
                'action': 'activate_scale',
                'academic_year_id': str(scale.academic_year_id),
                'reason': reason,
            })
        )

    return scale


def save_assessment_structure(term, grade_level, components: list[dict], actor, reason: str = None) -> AssessmentStructure:
    """
    Atomically creates or updates an AssessmentStructure for (term, grade_level).
    Enforces exactly QUIZ, CLASS_WORK, and EXAM kinds, each weight > 0, total weight exactly 100.
    Blocks changes if StudentScore rows exist under the structure unless grades.override + reason.
    Writes audit event to core.AuditEvent.
    """
    reason = (reason or '').strip()

    if not (user_has_permission(actor, PermissionCode.GRADES_CONFIGURE) or user_has_permission(actor, PermissionCode.GRADES_OVERRIDE)):
        raise PermissionDenied("User lacks required permission to configure assessment structures.")

    if not term.academic_year_id:
        raise ValidationError("Term must belong to an academic year.")

    if hasattr(grade_level, 'is_active') and not grade_level.is_active:
        raise ValidationError("Grade level must be active.")

    # Validate component kinds
    kinds = {c.get('kind') for c in components}
    required_kinds = {ComponentKind.QUIZ, ComponentKind.CLASS_WORK, ComponentKind.EXAM}
    if kinds != required_kinds or len(components) != 3:
        raise ValidationError("Assessment structure must define exactly QUIZ, CLASS_WORK, and EXAM component kinds.")

    total_weight = Decimal('0.00')
    for c in components:
        w = Decimal(str(c['weight']))
        if w <= Decimal('0.00'):
            raise ValidationError(f"Component '{c.get('name')}' weight must be strictly positive (> 0).")
        total_weight += w

    if total_weight != Decimal('100.00'):
        raise ValidationError(f"Total component weight must equal exactly 100% (got {total_weight}%).")

    with transaction.atomic():
        structure, created = AssessmentStructure.objects.select_for_update().get_or_create(
            term=term,
            grade_level=grade_level,
            defaults={'academic_year': term.academic_year}
        )

        has_scores = StudentScore.objects.filter(
            assessment_item__component__structure=structure
        ).exists()

        if has_scores:
            require_permission(actor, PermissionCode.GRADES_OVERRIDE)
            if not reason:
                raise ValidationError("An override reason is required to modify assessment structure components once student scores exist.")
        else:
            require_permission(actor, PermissionCode.GRADES_CONFIGURE)

        before_comps = list(
            structure.components.values('name', 'kind', 'weight', 'order')
        )

        # Update or create components
        for c in components:
            AssessmentComponent.objects.update_or_create(
                structure=structure,
                kind=c['kind'],
                defaults={
                    'name': c.get('name', c['kind']),
                    'weight': Decimal(str(c['weight'])),
                    'order': c.get('order', 0),
                }
            )

        after_comps = list(
            structure.components.values('name', 'kind', 'weight', 'order')
        )

        event_type = 'grades.setup_modified' if has_scores else 'grades.structure_saved'
        record_audit_event(
            event_type=event_type,
            actor=actor,
            object_type='AssessmentStructure',
            object_id=str(structure.pk),
            metadata=_serialize_audit_metadata({
                'action': 'save_assessment_structure',
                'term_id': str(term.pk),
                'grade_level_id': str(grade_level.pk),
                'before': before_comps,
                'after': after_comps,
                'reason': reason,
            })
        )

    return structure


def save_assessment_items(structure: AssessmentStructure, subject, items: list[dict], actor, reason: str = None) -> list[AssessmentItem]:
    """
    Atomically creates, updates, or deletes assessment items for (structure, subject).
    Enforces subject is active for grade_level (GradeLevelSubject).
    Items with scores can never be deleted. Changing max_score of an item with scores
    requires grades.override + reason.
    Writes audit event to core.AuditEvent.
    """
    reason = (reason or '').strip()

    # Subject must be assigned to grade level and active
    if not GradeLevelSubject.objects.filter(grade_level=structure.grade_level, subject=subject).exists():
        raise ValidationError(f"Subject '{subject.name}' is not assigned to grade level '{structure.grade_level.name}'.")

    if not subject.is_active:
        raise ValidationError(f"Subject '{subject.name}' is not active.")

    with transaction.atomic():
        # Global lock order 1: lock structure row
        locked_structure = AssessmentStructure.objects.select_for_update().get(id=structure.id)

        # Validate all components belong to this structure
        structure_component_ids = set(structure.components.values_list('id', flat=True))
        for item in items:
            comp_id = item['component'].id if hasattr(item['component'], 'id') else item['component']
            if comp_id not in structure_component_ids:
                raise ValidationError("All assessment items must belong to components of the given structure.")
            if Decimal(str(item['max_score'])) <= Decimal('0.0'):
                raise ValidationError(f"Assessment item '{item.get('name')}' max_score must be positive (> 0).")

        # Unique names per component
        names_per_comp = {}
        for item in items:
            comp_id = item['component'].id if hasattr(item['component'], 'id') else item['component']
            name = item['name'].strip()
            if name in names_per_comp.setdefault(comp_id, set()):
                raise ValidationError(f"Duplicate item name '{name}' under the same component.")
            names_per_comp[comp_id].add(name)

        # Global lock order 3: lock item rows ordered by pk
        existing_items = list(AssessmentItem.objects.select_for_update().filter(
            component__structure=structure,
            subject=subject
        ).order_by('id'))
        existing_items_by_id = {i.id: i for i in existing_items}

        incoming_item_ids = {item['id'] for item in items if item.get('id')}

        # Check for attempted deletion of items with scores
        for ext in existing_items:
            if ext.id not in incoming_item_ids:
                if ext.scores.exists():
                    raise ValidationError(
                        f"Cannot delete assessment item '{ext.name}' because student scores are recorded for it."
                    )

        # Check for modification of max_score on items with scores
        modified_scored_item = False
        for item in items:
            if item.get('id') and item['id'] in existing_items_by_id:
                ext = existing_items_by_id[item['id']]
                if ext.scores.exists() and ext.max_score != Decimal(str(item['max_score'])):
                    modified_scored_item = True

        if modified_scored_item:
            require_permission(actor, PermissionCode.GRADES_OVERRIDE)
            if not reason:
                raise ValidationError("An override reason is required to change max_score on an item with recorded student scores.")
        else:
            require_permission(actor, PermissionCode.GRADES_CONFIGURE)

        # Delete removed items that have no scores
        for ext in existing_items:
            if ext.id not in incoming_item_ids:
                ext.delete()

        saved_items = []
        for item in items:
            comp = item['component'] if hasattr(item['component'], 'pk') else AssessmentComponent.objects.get(pk=item['component'])
            if item.get('id') and item['id'] in existing_items_by_id:
                obj = existing_items_by_id[item['id']]
                obj.name = item['name'].strip()
                obj.max_score = Decimal(str(item['max_score']))
                obj.order = item.get('order', obj.order)
                obj.save(update_fields=['name', 'max_score', 'order'])
            else:
                obj = AssessmentItem.objects.create(
                    component=comp,
                    subject=subject,
                    name=item['name'].strip(),
                    max_score=Decimal(str(item['max_score'])),
                    order=item.get('order', 0),
                )
            saved_items.append(obj)

        event_type = 'grades.setup_modified' if modified_scored_item else 'grades.items_saved'
        record_audit_event(
            event_type=event_type,
            actor=actor,
            object_type='AssessmentStructure',
            object_id=str(structure.pk),
            metadata=_serialize_audit_metadata({
                'action': 'save_assessment_items',
                'subject_id': str(subject.pk),
                'items_count': len(saved_items),
                'reason': reason,
            })
        )

    return saved_items


def structure_readiness(structure: AssessmentStructure, subject, scale: GradeScale = None) -> list[str]:
    """
    Checks grading readiness for a (structure, subject) pairing.
    Returns a list of problems using exact required error messages,
    or an empty list if configuration is fully complete.
    """
    problems = []

    # 1. Check active grade scale for academic year
    active_scale = scale
    if active_scale is None:
        active_scale = GradeScale.objects.filter(
            academic_year=structure.academic_year,
            is_active=True
        ).first()

    if active_scale is None:
        problems.append(
            f"Grading configuration incomplete: No active Grade Scale configured for Academic Year {structure.academic_year.name}."
        )

    # 2. Check component kinds
    components = list(structure.components.all())
    kinds_present = {c.kind for c in components}
    for expected_kind in (ComponentKind.QUIZ, ComponentKind.CLASS_WORK, ComponentKind.EXAM):
        if expected_kind not in kinds_present:
            problems.append(
                f"Grading configuration incomplete: Assessment structure for {structure.grade_level.name} is missing required component kind {expected_kind}."
            )

    # 3. Check total weights
    total_weights = sum((c.weight for c in components), Decimal('0.00'))
    if total_weights != Decimal('100.00'):
        if total_weights == total_weights.to_integral():
            formatted_weight = f"{total_weights.to_integral()}"
        else:
            formatted_weight = f"{total_weights.normalize():f}"
        problems.append(
            f"Grading configuration incomplete: Component weights for {subject.name} in {structure.grade_level.name} total {formatted_weight}%, but must equal exactly 100%."
        )

    # 4. Check assessment items per component
    for comp in components:
        items_count = comp.items.filter(subject=subject).count()
        if items_count == 0:
            problems.append(
                f"Grading configuration incomplete: Component '{comp.name}' has 0 assessment items defined for {subject.name}."
            )

    return problems
