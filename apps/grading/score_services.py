import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction, IntegrityError, connection
from django.utils import timezone

from apps.accounts.permissions import PermissionCode, user_has_permission
from apps.academics.models import GradeLevelSubject
from apps.core.services import record_audit_event
from apps.grading.models import (
    AssessmentItem,
    AssessmentStructure,
    ComponentKind,
    ScoreSheet,
    ScoreStatus,
    SheetStatus,
    StudentScore,
    TermGradeSnapshot,
)
from apps.grading.services import require_permission, structure_readiness, _serialize_audit_metadata
from apps.staff.models import SubjectTeacherAssignment
from apps.students.models import Enrollment, EnrollmentStatus


class StaleSaveError(Exception):
    """Raised when an operation's expected version does not match the current sheet version."""
    pass


def sheet_roster(section, term):
    """
    Pure read function defining who is on a score sheet.
    Default rule (PENDING user confirmation):
    Students whose LATEST enrollment overlapping the term window
    (start_date <= term.end_date and (end_date is null or end_date >= term.start_date),
    status not CANCELLED) is in this section.
    
    A student transferred A->B mid-term appears only on B.
    A student whose last enrollment ended inside the term (withdrawn/transferred out)
    is listed with left_on set and is excluded from the submit-completeness requirement.
    """
    latest_subquery = (
        Enrollment.objects
        .filter(
            student_id=models.OuterRef('student_id'),
            start_date__lte=term.end_date,
        )
        .exclude(status=EnrollmentStatus.CANCELLED)
        .filter(
            models.Q(end_date__isnull=True) | models.Q(end_date__gte=term.start_date)
        )
        .order_by('-start_date', '-id')
        .values('id')[:1]
    )

    enrollments = (
        Enrollment.objects
        .filter(
            section=section,
            start_date__lte=term.end_date,
        )
        .exclude(status=EnrollmentStatus.CANCELLED)
        .filter(
            models.Q(end_date__isnull=True) | models.Q(end_date__gte=term.start_date)
        )
        .filter(id=models.Subquery(latest_subquery))
        .select_related('student')
        .order_by('student__last_name', 'student__first_name', 'student__admission_number')
    )

    students = []
    for e in enrollments:
        student = e.student
        if e.end_date and e.end_date <= term.end_date:
            student.left_on = e.end_date
        else:
            student.left_on = None
        student.enrollment = e
        students.append(student)

    return students


def sheet_expected_cells(sheet, include_leavers=True):
    """
    Pure read function returning list of (student, item) pairs expected on the score sheet.
    Bulk-queried without N+1 queries.
    """
    roster = sheet_roster(sheet.section, sheet.term)
    items = list(AssessmentItem.objects.filter(
        component__structure__term=sheet.term,
        component__structure__grade_level=sheet.section.grade_level,
        subject=sheet.subject
    ).select_related('component').order_by('component__order', 'order', 'id'))

    expected = []
    for student in roster:
        if not include_leavers and student.left_on is not None:
            continue
        for item in items:
            expected.append((student, item))
    return expected


def sheet_missing_cells(sheet):
    """
    Pure read function returning list of (student, item) pairs missing score entries.
    Students who left mid-term (student.left_on is not None) are excluded from completeness.
    Uses exactly 3 bulk queries (roster, items, existing scores) regardless of student/item count.
    """
    roster = sheet_roster(sheet.section, sheet.term)
    required_students = [s for s in roster if s.left_on is None]
    if not required_students:
        return []

    items = list(AssessmentItem.objects.filter(
        component__structure__term=sheet.term,
        component__structure__grade_level=sheet.section.grade_level,
        subject=sheet.subject
    ).select_related('component').order_by('component__order', 'order', 'id'))

    if not items:
        return []

    existing = set(
        StudentScore.objects.filter(
            student__in=required_students,
            assessment_item__in=items
        ).values_list('student_id', 'assessment_item_id')
    )

    missing = []
    for student in required_students:
        for item in items:
            if (student.id, item.id) not in existing:
                missing.append((student, item))
    return missing


def begin_override_session(sheet, actor, reason):
    """
    Initiates a score override session for an actor on a score sheet.
    Requires grades.override permission and a non-empty stripped reason.
    Writes audit event 'grades.override_session_started' and returns the session event ID.
    """
    require_permission(actor, PermissionCode.GRADES_OVERRIDE)

    stripped_reason = (reason or '').strip()
    if not stripped_reason:
        raise ValidationError("An override reason is required.")

    event = record_audit_event(
        event_type='grades.override_session_started',
        actor=actor,
        object_type='ScoreSheet',
        object_id=str(sheet.pk),
        metadata=_serialize_audit_metadata({
            'action': 'begin_override_session',
            'sheet_id': str(sheet.pk),
            'reason': stripped_reason,
        })
    )
    return str(event.id)


def validate_override_session(override_session_id, actor, sheet):
    """
    Validates an override session ID:
    - Event must exist and have event_type 'grades.override_session_started'
    - Actor must match the session creator
    - Object must match the given score sheet
    - Age must not exceed GRADING_OVERRIDE_SESSION_MINUTES (default 60 minutes)
    """
    from apps.core.models import AuditEvent

    if not override_session_id:
        raise ValidationError("An override session is required.")

    session_event = AuditEvent.objects.filter(
        id=override_session_id,
        event_type='grades.override_session_started'
    ).first()

    if not session_event:
        raise ValidationError("Invalid override session ID.")
    if session_event.actor_id != actor.id:
        raise ValidationError("Override session does not belong to this user.")
    if session_event.object_id != str(sheet.id):
        raise ValidationError("Override session does not belong to this score sheet.")

    max_minutes = getattr(settings, 'GRADING_OVERRIDE_SESSION_MINUTES', 60)
    expiry_time = session_event.timestamp + datetime.timedelta(minutes=max_minutes)
    if timezone.now() > expiry_time:
        raise ValidationError("Override session has expired.")

    return session_event


def save_score_cell(section, subject, term, student, item, status, raw_score, reason, actor, override_session_id=None):
    """
    Saves a score cell for a student on an assessment item.
    - Locks the item row with select_for_update(no_key=True) to prevent races with setup changes.
    - Creates ScoreSheet on first save (retrying on unique race) refusing if structure readiness is incomplete.
    - Validates academic year, active subject, structure match, roster presence, snapshot absence, and score bounds.
    - Role and window enforcement:
        * Active assigned subject teacher with grades.enter:
            - DRAFT: free editing, NO audit event written.
            - SUBMITTED within GRADING_CORRECTION_WINDOW_DAYS: correction requiring reason, logs grades.score_corrected.
            - LOCKED or past window: refused unless override session.
        * All other users (including Head Teacher and Admin): require active override session, logs grades.cell_override_save.
        * Excusing an EXAM item always requires the override path.
    - Idempotent: identical existing data results in no write, no version bump, and no audit.
    - Every real change bumps sheet.version and returns the new version.
    """
    from apps.core.models import AuditEvent

    # Validate cross-model relationship integrity
    if term.academic_year_id != section.academic_year_id:
        raise ValidationError("Term academic year does not match section academic year.")

    if not GradeLevelSubject.objects.filter(grade_level=section.grade_level, subject=subject).exists():
        raise ValidationError(f"Subject '{subject.name}' is not assigned to grade level '{section.grade_level.name}'.")

    if not subject.is_active:
        raise ValidationError(f"Subject '{subject.name}' is not active.")

    if item.subject_id != subject.id:
        raise ValidationError(f"Assessment item '{item.name}' does not belong to subject '{subject.name}'.")

    if (item.component.structure.term_id != term.id or
            item.component.structure.grade_level_id != section.grade_level_id):
        raise ValidationError("Assessment item does not belong to the assessment structure for this term and grade level.")

    # Validate student is on sheet roster
    roster = sheet_roster(section, term)
    roster_ids = {s.id for s in roster}
    if student.id not in roster_ids:
        raise ValidationError(f"Student '{student.admission_number}' is not enrolled in section '{section.name}' for this term.")

    # Validate no TermGradeSnapshot exists
    if TermGradeSnapshot.objects.filter(student=student, subject=subject, term=term).exists():
        raise ValidationError(
            f"Cannot save score: a final TermGradeSnapshot already exists for student '{student.admission_number}' in '{subject.name}' for this term."
        )

    stripped_reason = (reason or '').strip()

    structure = AssessmentStructure.objects.filter(
        term=term, grade_level=section.grade_level
    ).first()
    if not structure:
        raise ValidationError("Grading configuration incomplete: Assessment structure does not exist.")

    with transaction.atomic():
        # Global lock order 1: share-lock structure row
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM grading_assessmentstructure WHERE id = %s FOR SHARE",
                [structure.id]
            )

        # Global lock order 2: lock or create ScoreSheet row
        sheet = ScoreSheet.objects.select_for_update().filter(
            section=section, term=term, subject=subject
        ).first()

        if not sheet:
            problems = structure_readiness(structure, subject)
            if problems:
                raise ValidationError(f"Grading configuration incomplete: {'; '.join(problems)}")

            # Create sheet with retry on unique race
            try:
                sheet = ScoreSheet.objects.create(
                    section=section,
                    term=term,
                    subject=subject,
                    status=SheetStatus.DRAFT
                )
            except IntegrityError:
                sheet = ScoreSheet.objects.select_for_update().get(
                    section=section,
                    term=term,
                    subject=subject
                )

        # Global lock order 3: share-lock item row
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM grading_assessmentitem WHERE id = %s FOR SHARE",
                [item.id]
            )
        locked_item = AssessmentItem.objects.select_related('component').get(id=item.id)

        # Validate score inputs
        if status == ScoreStatus.SCORED:
            if raw_score is None:
                raise ValidationError("Raw score is required when status is SCORED.")
            raw = Decimal(str(raw_score))
            # Reject more than 1 decimal place without silent rounding
            if raw.as_tuple().exponent < -1 and raw.normalize().as_tuple().exponent < -1:
                raise ValidationError("Raw score may have at most 1 decimal place.")
            if raw < Decimal('0.0') or raw > locked_item.max_score:
                raise ValidationError(f"Raw score must be between 0.0 and {locked_item.max_score} (got {raw}).")
        elif status in (ScoreStatus.ABSENT, ScoreStatus.NOT_TAKEN):
            if raw_score is not None:
                raise ValidationError(f"Raw score must be None for status '{status}'.")
            raw = None
        elif status == ScoreStatus.EXCUSED:
            if raw_score is not None:
                raise ValidationError("Raw score must be None for status 'EXCUSED'.")
            raw = None
            if not stripped_reason:
                raise ValidationError("A non-empty reason is mandatory when status is EXCUSED.")
        else:
            raise ValidationError(f"Invalid score status: '{status}'.")

        # Excusing an EXAM item requires the override path
        is_exam_excuse = (locked_item.component.kind == ComponentKind.EXAM and status == ScoreStatus.EXCUSED)

        # Evaluate actor authorization
        today = timezone.localdate()
        has_enter_perm = user_has_permission(actor, PermissionCode.GRADES_ENTER)
        is_assigned_teacher = SubjectTeacherAssignment.objects.filter(
            section=section,
            subject=subject,
            staff__user=actor,
            is_active=True,
            start_date__lte=today
        ).filter(
            models.Q(end_date__isnull=True) | models.Q(end_date__gte=today)
        ).exists() and has_enter_perm

        is_correction = False
        is_override = False
        session_reason = ''

        if is_assigned_teacher and not is_exam_excuse:
            if sheet.status == SheetStatus.DRAFT:
                # Free editing by assigned teacher; writes NO audit event
                pass
            elif sheet.status == SheetStatus.SUBMITTED:
                # Check correction window
                window_days = getattr(settings, 'GRADING_CORRECTION_WINDOW_DAYS', 3)
                tz = ZoneInfo(settings.TIME_ZONE)
                submitted_at_tz = sheet.submitted_at.astimezone(tz)
                deadline = submitted_at_tz + datetime.timedelta(days=window_days)
                now_tz = timezone.now().astimezone(tz)

                if now_tz <= deadline:
                    if not stripped_reason:
                        raise ValidationError("A reason is required to correct scores on a submitted sheet.")
                    is_correction = True
                else:
                    # Past window: refused unless override
                    is_assigned_teacher = False
            else:
                # LOCKED: refused unless override
                is_assigned_teacher = False

        if not is_assigned_teacher or is_exam_excuse:
            # Must use override session
            if not override_session_id:
                if is_exam_excuse:
                    raise ValidationError("Excusing an EXAM item requires an active override session.")
                if sheet.status == SheetStatus.LOCKED:
                    raise PermissionDenied("Score sheet is locked. An override session is required to edit scores.")
                if sheet.status == SheetStatus.SUBMITTED and not is_correction:
                    raise PermissionDenied("Correction window has expired. An override session is required to edit scores.")
                raise PermissionDenied("An override session is required to enter or modify scores for this sheet.")

            session_event = validate_override_session(override_session_id, actor, sheet)
            is_override = True
            metadata = session_event.metadata if isinstance(session_event.metadata, dict) else {}
            session_reason = metadata.get('reason', '')

        # Check idempotence against existing StudentScore
        existing = StudentScore.objects.filter(student=student, assessment_item=locked_item).first()
        if existing:
            same_status = (existing.status == status)
            same_score = (existing.raw_score == raw)
            same_reason = ((existing.reason or '').strip() == stripped_reason)
            if same_status and same_score and same_reason:
                # Identical data: no write, no version bump, no audit
                return sheet.version

            before_status = existing.status
            before_score = existing.raw_score
            existing.status = status
            existing.raw_score = raw
            existing.reason = stripped_reason
            existing.entered_by = actor
            existing.entered_in_section = section
            existing.save(update_fields=['status', 'raw_score', 'reason', 'entered_by', 'entered_in_section', 'updated_at'])
        else:
            before_status = None
            before_score = None
            StudentScore.objects.create(
                student=student,
                assessment_item=locked_item,
                entered_in_section=section,
                status=status,
                raw_score=raw,
                reason=stripped_reason,
                entered_by=actor
            )

        # Bump sheet version
        sheet.version += 1
        sheet.save(update_fields=['version'])

        # Audit event writing
        if is_override:
            record_audit_event(
                event_type='grades.cell_override_save',
                actor=actor,
                object_type='ScoreSheet',
                object_id=str(sheet.pk),
                metadata=_serialize_audit_metadata({
                    'override_session_id': str(override_session_id),
                    'reason': stripped_reason or session_reason,
                    'student_id': str(student.id),
                    'item_id': str(locked_item.id),
                    'sheet_id': str(sheet.id),
                    'before': {
                        'status': before_status,
                        'raw_score': str(before_score) if before_score is not None else None
                    },
                    'after': {
                        'status': status,
                        'raw_score': str(raw) if raw is not None else None
                    },
                })
            )
        elif is_correction:
            record_audit_event(
                event_type='grades.score_corrected',
                actor=actor,
                object_type='ScoreSheet',
                object_id=str(sheet.pk),
                metadata=_serialize_audit_metadata({
                    'reason': stripped_reason,
                    'actor_id': str(actor.id),
                    'sheet_id': str(sheet.id),
                    'student_id': str(student.id),
                    'item_id': str(locked_item.id),
                    'before': {
                        'status': before_status,
                        'raw_score': str(before_score) if before_score is not None else None
                    },
                    'after': {
                        'status': status,
                        'raw_score': str(raw) if raw is not None else None
                    },
                })
            )
        # Note: Draft saves by the assigned teacher write NO audit event.

        return sheet.version


def submit_sheet(sheet, actor, expected_version):
    """
    Submits a score sheet from DRAFT to SUBMITTED status.
    - Requires active assigned subject teacher with grades.enter, or grades.override.
    - Sheet must be in DRAFT status.
    - Raises StaleSaveError if sheet.version != expected_version.
    - Validates completeness via sheet_missing_cells: missing rows block submission,
      reporting total missing count and details of the first 20 cells.
    - Sets SUBMITTED status, submitted_at, submitted_by, version+1.
    - Writes audit event 'grades.sheet_submitted'.
    """
    structure = AssessmentStructure.objects.filter(
        term=sheet.term, grade_level=sheet.section.grade_level
    ).first()

    with transaction.atomic():
        # Global lock order 1: share-lock structure row
        if structure:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT id FROM grading_assessmentstructure WHERE id = %s FOR SHARE",
                    [structure.id]
                )

        # Global lock order 2: lock ScoreSheet row
        sheet = ScoreSheet.objects.select_for_update().get(id=sheet.id)

        # Check permissions
        today = timezone.localdate()
        is_assigned_teacher = SubjectTeacherAssignment.objects.filter(
            section=sheet.section,
            subject=sheet.subject,
            staff__user=actor,
            is_active=True,
            start_date__lte=today
        ).filter(
            models.Q(end_date__isnull=True) | models.Q(end_date__gte=today)
        ).exists() and user_has_permission(actor, PermissionCode.GRADES_ENTER)

        if not is_assigned_teacher:
            require_permission(actor, PermissionCode.GRADES_OVERRIDE)

        if sheet.status != SheetStatus.DRAFT:
            raise ValidationError(f"Sheet must be in DRAFT status to submit (currently '{sheet.status}').")

        if sheet.version != expected_version:
            raise StaleSaveError(f"Score sheet version mismatch: expected {expected_version}, got {sheet.version}.")

        missing = sheet_missing_cells(sheet)
        if missing:
            count = len(missing)
            first_20 = missing[:20]
            cells_repr = [f"{c[0].admission_number}:{c[1].name}" for c in first_20]
            raise ValidationError(
                f"Cannot submit sheet: {count} required score cells are missing. "
                f"First {len(first_20)}: {', '.join(cells_repr)}"
            )

        now = timezone.now()
        before_status = sheet.status
        sheet.status = SheetStatus.SUBMITTED
        sheet.submitted_at = now
        sheet.submitted_by = actor
        sheet.version += 1
        sheet.save(update_fields=['status', 'submitted_at', 'submitted_by', 'version'])

        record_audit_event(
            event_type='grades.sheet_submitted',
            actor=actor,
            object_type='ScoreSheet',
            object_id=str(sheet.pk),
            metadata=_serialize_audit_metadata({
                'action': 'submit_sheet',
                'sheet_id': str(sheet.pk),
                'version': sheet.version,
                'submitted_at': str(now),
                'before': {
                    'status': before_status,
                    'version': expected_version,
                },
                'after': {
                    'status': sheet.status,
                    'version': sheet.version,
                },
                'reason': None,
            })
        )

        return sheet


def reopen_sheet(sheet, actor, reason, expected_version):
    """
    Reopens a SUBMITTED or LOCKED score sheet back to DRAFT status.
    - Override only: requires grades.override permission and non-empty stripped reason.
    - Refused if any TermGradeSnapshot exists for this sheet's students/subject/term.
    - Raises StaleSaveError if sheet.version != expected_version.
    - Sets DRAFT status, clears submitted and locked stamps, bumps version+1.
    - Writes audit event 'grades.sheet_reopened'.
    """
    require_permission(actor, PermissionCode.GRADES_OVERRIDE)

    stripped_reason = (reason or '').strip()
    if not stripped_reason:
        raise ValidationError("A reason is required to reopen a score sheet.")

    structure = AssessmentStructure.objects.filter(
        term=sheet.term, grade_level=sheet.section.grade_level
    ).first()

    with transaction.atomic():
        # Global lock order 1: share-lock structure row
        if structure:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT id FROM grading_assessmentstructure WHERE id = %s FOR SHARE",
                    [structure.id]
                )

        # Global lock order 2: lock ScoreSheet row
        sheet = ScoreSheet.objects.select_for_update().get(id=sheet.id)

        if sheet.status not in (SheetStatus.SUBMITTED, SheetStatus.LOCKED):
            raise ValidationError(f"Only SUBMITTED or LOCKED sheets can be reopened (currently '{sheet.status}').")

        if sheet.version != expected_version:
            raise StaleSaveError(f"Score sheet version mismatch: expected {expected_version}, got {sheet.version}.")

        roster = sheet_roster(sheet.section, sheet.term)
        if TermGradeSnapshot.objects.filter(student__in=roster, subject=sheet.subject, term=sheet.term).exists():
            raise ValidationError(
                "Cannot reopen sheet: TermGradeSnapshot records already exist for this sheet's students and subject."
            )

        sheet.status = SheetStatus.DRAFT
        sheet.locked_at = None
        sheet.locked_by = None
        sheet.submitted_at = None
        sheet.submitted_by = None
        sheet.version += 1
        sheet.save(update_fields=['status', 'locked_at', 'locked_by', 'submitted_at', 'submitted_by', 'version'])

        record_audit_event(
            event_type='grades.sheet_reopened',
            actor=actor,
            object_type='ScoreSheet',
            object_id=str(sheet.pk),
            metadata=_serialize_audit_metadata({
                'action': 'reopen_sheet',
                'reason': stripped_reason,
                'sheet_id': str(sheet.pk),
                'version': sheet.version,
            })
        )

        return sheet
