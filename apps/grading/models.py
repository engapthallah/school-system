import uuid
from decimal import Decimal
from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DecimalRangeField, RangeOperators
from django.db import models
from apps.core.models import BaseModel


class NumRange(models.Func):
    """PostgreSQL numrange function wrapper for Decimal ranges with dynamic bounds."""
    function = 'numrange'
    output_field = DecimalRangeField()

    def __init__(self, min_field, max_field, bounds_field):
        super().__init__(models.F(min_field), models.F(max_field), models.F(bounds_field))


class ScoreStatus(models.TextChoices):
    SCORED = 'SCORED', 'Scored'
    ABSENT = 'ABSENT', 'Absent'
    NOT_TAKEN = 'NOT_TAKEN', 'Not Taken'
    EXCUSED = 'EXCUSED', 'Excused'


class SheetStatus(models.TextChoices):
    DRAFT = 'DRAFT', 'Draft'
    SUBMITTED = 'SUBMITTED', 'Submitted'
    LOCKED = 'LOCKED', 'Locked'


class SnapshotStatus(models.TextChoices):
    COMPLETE = 'COMPLETE', 'Complete'
    INCOMPLETE = 'INCOMPLETE', 'Incomplete'
    EXEMPT = 'EXEMPT', 'Exempt'


class ComponentKind(models.TextChoices):
    QUIZ = 'QUIZ', 'Quiz'
    CLASS_WORK = 'CLASS_WORK', 'Class Work'
    EXAM = 'EXAM', 'Exam'


class GradeScale(BaseModel):
    """Grade scale definition attached to an academic year."""
    academic_year = models.ForeignKey(
        'academics.AcademicYear',
        on_delete=models.CASCADE,
        related_name='grade_scales'
    )
    name = models.CharField(max_length=100)
    pass_mark = models.DecimalField(max_digits=4, decimal_places=1, default=Decimal('50.0'))
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['academic_year', 'name']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(pass_mark__gte=Decimal('0.0'), pass_mark__lte=Decimal('100.0')),
                name='grade_scale_pass_mark_range'
            ),
            models.UniqueConstraint(
                fields=['academic_year'],
                condition=models.Q(is_active=True),
                name='unique_active_grade_scale_per_year'
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.academic_year.name})"


class GradeBand(BaseModel):
    """Individual letter grade band inside a GradeScale."""
    scale = models.ForeignKey(
        GradeScale,
        on_delete=models.CASCADE,
        related_name='bands'
    )
    letter = models.CharField(max_length=10)
    min_score = models.DecimalField(max_digits=4, decimal_places=1)
    max_score = models.DecimalField(max_digits=4, decimal_places=1)
    bounds = models.CharField(
        max_length=2,
        default='[)',
        help_text="'[)' for normal bands, '[]' for top band"
    )
    order = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ['scale', 'order', '-min_score']
        constraints = [
            ExclusionConstraint(
                name='prevent_grade_scale_band_overlap',
                expressions=[
                    ('scale', RangeOperators.EQUAL),
                    (NumRange('min_score', 'max_score', 'bounds'), RangeOperators.OVERLAPS),
                ],
                deferrable=models.Deferrable.DEFERRED,
            ),
            models.CheckConstraint(
                condition=models.Q(bounds__in=['[)', '[]']),
                name='grade_band_bounds_valid'
            ),
            models.CheckConstraint(
                condition=models.Q(max_score__gt=models.F('min_score')),
                name='grade_band_max_gt_min'
            ),
            models.CheckConstraint(
                condition=~models.Q(bounds='[]') | models.Q(max_score=Decimal('100.0')),
                name='grade_band_inclusive_upper_only_at_100'
            ),
            models.CheckConstraint(
                condition=models.Q(min_score__gte=Decimal('0.0'), max_score__lte=Decimal('100.0')),
                name='grade_band_score_range'
            ),
            models.UniqueConstraint(
                fields=['scale', 'letter'],
                name='unique_grade_band_letter_per_scale'
            ),
            models.UniqueConstraint(
                fields=['scale', 'order'],
                name='unique_grade_band_order_per_scale'
            ),
        ]

    def __str__(self):
        return f"{self.letter}: {self.min_score} - {self.max_score} ({self.bounds})"


class AssessmentStructure(BaseModel):
    """Assessment component structure and locking header per (term, grade_level)."""
    academic_year = models.ForeignKey(
        'academics.AcademicYear',
        on_delete=models.CASCADE,
        related_name='assessment_structures'
    )
    term = models.ForeignKey(
        'academics.Term',
        on_delete=models.CASCADE,
        related_name='assessment_structures'
    )
    grade_level = models.ForeignKey(
        'academics.GradeLevel',
        on_delete=models.CASCADE,
        related_name='assessment_structures'
    )
    is_locked = models.BooleanField(default=False)
    locked_at = models.DateTimeField(null=True, blank=True)
    locked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='locked_assessment_structures'
    )
    lock_notes = models.TextField(blank=True)

    class Meta:
        ordering = ['term', 'grade_level']
        constraints = [
            models.UniqueConstraint(
                fields=['term', 'grade_level'],
                name='unique_assessment_structure_per_term_grade'
            ),
        ]

    def __str__(self):
        return f"{self.grade_level.name} - {self.term.name}"


class AssessmentComponent(BaseModel):
    """Component inside structure (e.g. Quiz 20%, Class Work 20%, Exam 60%)."""
    structure = models.ForeignKey(
        AssessmentStructure,
        on_delete=models.CASCADE,
        related_name='components'
    )
    name = models.CharField(max_length=50)
    kind = models.CharField(
        max_length=20,
        choices=ComponentKind.choices,
        default=ComponentKind.QUIZ
    )
    weight = models.DecimalField(max_digits=5, decimal_places=2)
    order = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ['structure', 'order', 'name']
        constraints = [
            models.UniqueConstraint(
                fields=['structure', 'name'],
                name='unique_component_name_per_structure'
            ),
            models.UniqueConstraint(
                fields=['structure', 'kind'],
                name='unique_component_kind_per_structure'
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=[
                    ComponentKind.QUIZ,
                    ComponentKind.CLASS_WORK,
                    ComponentKind.EXAM
                ]),
                name='assessment_component_kind_valid'
            ),
            models.CheckConstraint(
                condition=models.Q(weight__gt=Decimal('0.0'), weight__lte=Decimal('100.0')),
                name='assessment_component_weight_positive'
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.weight}%)"


class AssessmentItem(BaseModel):
    """Individual item under a component for a specific subject (e.g. Quiz 1, Midterm Exam)."""
    component = models.ForeignKey(
        AssessmentComponent,
        on_delete=models.CASCADE,
        related_name='items'
    )
    subject = models.ForeignKey(
        'academics.Subject',
        on_delete=models.CASCADE,
        related_name='assessment_items'
    )
    name = models.CharField(max_length=100)
    max_score = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('100.0'))
    order = models.PositiveIntegerField(default=1)
    date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ['component', 'order', 'name']
        constraints = [
            models.UniqueConstraint(
                fields=['component', 'subject', 'name'],
                name='unique_item_name_per_component_subject'
            ),
            models.CheckConstraint(
                condition=models.Q(max_score__gt=Decimal('0.0')),
                name='assessment_item_max_score_positive'
            ),
        ]

    def __str__(self):
        return f"{self.subject.name} - {self.name} (Max {self.max_score})"


class ScoreSheet(BaseModel):
    """Workflow header governing draft/submit/lock for a section's subject grading in a term."""
    section = models.ForeignKey(
        'academics.Section',
        on_delete=models.PROTECT,
        related_name='score_sheets'
    )
    term = models.ForeignKey(
        'academics.Term',
        on_delete=models.PROTECT,
        related_name='score_sheets'
    )
    subject = models.ForeignKey(
        'academics.Subject',
        on_delete=models.PROTECT,
        related_name='score_sheets'
    )
    status = models.CharField(
        max_length=20,
        choices=SheetStatus.choices,
        default=SheetStatus.DRAFT
    )
    version = models.PositiveIntegerField(default=1)
    submitted_at = models.DateTimeField(null=True, blank=True)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='submitted_score_sheets'
    )
    locked_at = models.DateTimeField(null=True, blank=True)
    locked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='locked_score_sheets'
    )

    class Meta:
        ordering = ['section', 'subject', 'term']
        constraints = [
            models.UniqueConstraint(
                fields=['section', 'term', 'subject'],
                name='unique_scoresheet_per_section_term_subject'
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=[SheetStatus.DRAFT, SheetStatus.SUBMITTED, SheetStatus.LOCKED]),
                name='scoresheet_status_valid'
            ),
            models.CheckConstraint(
                condition=(
                    (~models.Q(status=SheetStatus.DRAFT) | models.Q(locked_at__isnull=True, locked_by__isnull=True)) &
                    (~models.Q(status=SheetStatus.SUBMITTED) | models.Q(submitted_at__isnull=False, submitted_by__isnull=False, locked_at__isnull=True)) &
                    (~models.Q(status=SheetStatus.LOCKED) | models.Q(submitted_at__isnull=False, locked_at__isnull=False))
                ),
                name='scoresheet_status_stamps_valid'
            ),
        ]

    def __str__(self):
        return f"{self.section.name} - {self.subject.name} ({self.term.name}) [{self.status}]"


class StudentScore(BaseModel):
    """Individual score entered for a student on an assessment item."""
    student = models.ForeignKey(
        'students.Student',
        on_delete=models.PROTECT,
        related_name='scores'
    )
    assessment_item = models.ForeignKey(
        AssessmentItem,
        on_delete=models.PROTECT,
        related_name='scores'
    )
    entered_in_section = models.ForeignKey(
        'academics.Section',
        on_delete=models.PROTECT,
        related_name='entered_scores'
    )
    status = models.CharField(
        max_length=20,
        choices=ScoreStatus.choices,
        default=ScoreStatus.SCORED
    )
    raw_score = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    reason = models.CharField(
        max_length=255,
        blank=True,
        help_text="Mandatory if status is EXCUSED"
    )
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='entered_student_scores'
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['student', 'assessment_item']
        constraints = [
            models.UniqueConstraint(
                fields=['student', 'assessment_item'],
                name='unique_student_assessment_score'
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=[
                    ScoreStatus.SCORED,
                    ScoreStatus.ABSENT,
                    ScoreStatus.NOT_TAKEN,
                    ScoreStatus.EXCUSED
                ]),
                name='studentscore_status_valid'
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(status=ScoreStatus.SCORED) & models.Q(raw_score__isnull=False)) |
                    (~models.Q(status=ScoreStatus.SCORED) & models.Q(raw_score__isnull=True))
                ),
                name='studentscore_raw_score_matches_status'
            ),
            models.CheckConstraint(
                condition=models.Q(raw_score__gte=Decimal('0.0')) | models.Q(raw_score__isnull=True),
                name='studentscore_raw_score_non_negative'
            ),
            models.CheckConstraint(
                condition=~models.Q(status=ScoreStatus.EXCUSED) | models.Q(reason__regex=r'\S'),
                name='studentscore_excused_requires_reason'
            ),
        ]

    def __str__(self):
        return f"{self.student.admission_number}: {self.assessment_item.name} -> {self.status} ({self.raw_score})"


class TermGradeSnapshot(BaseModel):
    """Immutable, append-only final grade snapshot per student, subject, and term."""
    student = models.ForeignKey(
        'students.Student',
        on_delete=models.PROTECT,
        related_name='term_grade_snapshots'
    )
    subject = models.ForeignKey(
        'academics.Subject',
        on_delete=models.PROTECT,
        related_name='term_grade_snapshots'
    )
    academic_year = models.ForeignKey(
        'academics.AcademicYear',
        on_delete=models.PROTECT,
        related_name='term_grade_snapshots'
    )
    term = models.ForeignKey(
        'academics.Term',
        on_delete=models.PROTECT,
        related_name='term_grade_snapshots'
    )
    grade_level = models.ForeignKey(
        'academics.GradeLevel',
        on_delete=models.PROTECT,
        related_name='term_grade_snapshots'
    )
    section = models.ForeignKey(
        'academics.Section',
        on_delete=models.PROTECT,
        related_name='term_grade_snapshots'
    )
    status = models.CharField(
        max_length=20,
        choices=SnapshotStatus.choices
    )
    final_numeric_score = models.DecimalField(
        max_digits=4,
        decimal_places=1,
        null=True,
        blank=True
    )
    final_letter_grade = models.CharField(max_length=10, blank=True)
    scale_snapshot = models.JSONField(help_text="Frozen grade scale bands and pass mark")
    weights_snapshot = models.JSONField(help_text="Frozen component weights and item counts")
    version = models.PositiveIntegerField(default=1)
    is_current = models.BooleanField(default=True)
    locked_at = models.DateTimeField(auto_now_add=True)
    locked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='authorized_snapshots'
    )

    class Meta:
        ordering = ['student', 'subject', 'term', '-version']
        constraints = [
            models.UniqueConstraint(
                fields=['student', 'subject', 'term'],
                condition=models.Q(is_current=True),
                name='unique_current_term_grade_snapshot'
            ),
            models.UniqueConstraint(
                fields=['student', 'subject', 'term', 'version'],
                name='unique_term_grade_snapshot_version'
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=[
                    SnapshotStatus.COMPLETE,
                    SnapshotStatus.INCOMPLETE,
                    SnapshotStatus.EXEMPT
                ]),
                name='termgradesnapshot_status_valid'
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(status=SnapshotStatus.COMPLETE) & models.Q(final_numeric_score__isnull=False) & ~models.Q(final_letter_grade='')) |
                    (~models.Q(status=SnapshotStatus.COMPLETE) & models.Q(final_numeric_score__isnull=True) & models.Q(final_letter_grade=''))
                ),
                name='termgradesnapshot_score_matches_status'
            ),
        ]

    def __str__(self):
        return f"{self.student.admission_number} - {self.subject.name} ({self.term.name}) v{self.version}: {self.status} {self.final_letter_grade}"

    def supersede(self):
        """
        Marks this snapshot as superseded by atomically flipping is_current to False.
        Uses queryset update so updated_at is untouched, satisfying the database append-only trigger.
        """
        if not self.is_current:
            raise ValueError("Cannot supersede an already inactive snapshot.")
        rows_updated = TermGradeSnapshot.objects.filter(pk=self.pk, is_current=True).update(is_current=False)
        if rows_updated == 0:
            raise ValueError("Failed to supersede: snapshot was not found or already superseded.")
        self.is_current = False
        return rows_updated

    def save(self, *args, **kwargs):
        """Python-level safeguard: direct updates via save() are prohibited; use supersede()."""
        if self.pk and TermGradeSnapshot.objects.filter(pk=self.pk).exists():
            raise PermissionError(
                "TermGradeSnapshot records are append-only. Direct updates via save() are prohibited; use supersede() instead."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """Python-level safeguard: snapshot records can never be deleted."""
        raise PermissionError("TermGradeSnapshot records are append-only and cannot be deleted.")
