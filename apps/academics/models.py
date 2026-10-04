from django.db import models
from django.db.models import Q, UniqueConstraint, F, Value
from django.core.exceptions import ValidationError
from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateRangeField, RangeOperators
from simple_history.models import HistoricalRecords
from apps.core.models import BaseModel


class DateRange(models.Func):
    function = 'daterange'
    output_field = DateRangeField()

    def __init__(self, start_field, end_field, bounds='[]'):
        super().__init__(F(start_field), F(end_field), Value(bounds))


def get_default_section_capacity():
    """Callable default returning DEFAULT_SECTION_CAPACITY from settings."""
    return getattr(settings, 'DEFAULT_SECTION_CAPACITY', 35)


class AcademicYear(BaseModel):
    """Academic Year model with single current year constraint and date checks."""
    name = models.CharField(max_length=100, help_text="e.g. 2026-2027 Academic Year")
    start_date = models.DateField()
    end_date = models.DateField()
    is_current = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ['-start_date']
        constraints = [
            UniqueConstraint(
                fields=['is_current'],
                condition=Q(is_current=True),
                name='unique_current_academic_year'
            ),
            ExclusionConstraint(
                name='prevent_academic_year_overlap',
                expressions=[
                    (DateRange('start_date', 'end_date', '[]'), RangeOperators.OVERLAPS),
                ],
            ),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.start_date and self.end_date and self.start_date >= self.end_date:
            raise ValidationError({'end_date': "Academic Year end date must be after the start date."})


class Term(BaseModel):
    """Academic Term model bounded to an AcademicYear with strict date checks."""
    academic_year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE, related_name='terms')
    name = models.CharField(max_length=100, help_text="e.g. Term 1, Fall Term")
    order = models.PositiveIntegerField(help_text="Sequence order of term within the year")
    start_date = models.DateField()
    end_date = models.DateField()
    is_active = models.BooleanField(default=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ['academic_year', 'order']
        unique_together = ('academic_year', 'order')
        constraints = [
            ExclusionConstraint(
                name='prevent_term_overlap_within_year',
                expressions=[
                    ('academic_year', RangeOperators.EQUAL),
                    (DateRange('start_date', 'end_date', '[]'), RangeOperators.OVERLAPS),
                ],
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.academic_year.name})"

    def clean(self):
        super().clean()
        if self.start_date and self.end_date:
            if self.start_date >= self.end_date:
                raise ValidationError({'end_date': "Term end date must be after the start date."})
            
            # Enforce Term dates fall inside the AcademicYear range
            if self.academic_year:
                if self.start_date < self.academic_year.start_date or self.end_date > self.academic_year.end_date:
                    raise ValidationError(
                        "Term start and end dates must fall inside the Academic Year date range "
                        f"({self.academic_year.start_date} to {self.academic_year.end_date})."
                    )


class GradeLevel(BaseModel):
    """Grade Level model representing class/year stages (e.g. KG1, Grade 1)."""
    name = models.CharField(max_length=100)
    short_code = models.CharField(max_length=20, unique=True, db_index=True)
    order = models.PositiveIntegerField(help_text="Order used for promotion sequence")
    is_active = models.BooleanField(default=True)
    is_final_level = models.BooleanField(default=False, help_text="Designates graduating final grade level")
    min_age_years = models.PositiveIntegerField(null=True, blank=True, help_text="Optional minimum age on year start date")
    max_age_years = models.PositiveIntegerField(null=True, blank=True, help_text="Optional maximum age on year start date")

    history = HistoricalRecords()

    class Meta:
        ordering = ['order']

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.pk:
            original = GradeLevel.objects.filter(pk=self.pk).values('short_code').first()
            if original and original['short_code'] != self.short_code:
                raise ValidationError({'short_code': "GradeLevel short_code is immutable and cannot be altered once created."})

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class Shift(BaseModel):
    """Shift model representing school shifts (e.g. MORNING, AFTERNOON)."""
    name = models.CharField(max_length=100)
    code = models.CharField(max_length=20, unique=True, db_index=True)
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=1)

    history = HistoricalRecords()

    class Meta:
        ordering = ['order', 'name']

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.pk:
            original = Shift.objects.filter(pk=self.pk).values('code', 'is_active', 'start_time', 'end_time').first()
            if original:
                if original['code'] != self.code:
                    raise ValidationError({'code': "Shift code is immutable and cannot be altered once created."})
                time_changed = (original['start_time'] != self.start_time or original['end_time'] != self.end_time)
                deactivating = (original['is_active'] and not self.is_active)
                if deactivating or time_changed:
                    from apps.academics.services import can_archive_entity
                    check_type = 'shift' if deactivating else 'shift_time_change'
                    can_proceed, reason = can_archive_entity(check_type, self)
                    if not can_proceed:
                        if deactivating:
                            raise ValidationError({'is_active': f"Cannot deactivate shift: {reason}"})
                        else:
                            raise ValidationError({'start_time': f"Cannot change shift times: {reason}"})
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValidationError({'end_time': "End time must be later than start time."})

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


def get_default_shift_pk():
    """Callable default returning MORNING shift pk."""
    shift, _ = Shift.objects.get_or_create(
        code='MORNING',
        defaults={'name': 'Morning', 'order': 1, 'is_active': True}
    )
    return shift.pk


class Section(BaseModel):
    """Section model representing a class division for a grade level in an academic year."""
    grade_level = models.ForeignKey(GradeLevel, on_delete=models.CASCADE, related_name='sections')
    academic_year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE, related_name='sections')
    shift = models.ForeignKey(Shift, on_delete=models.PROTECT, related_name='sections', default=get_default_shift_pk)
    name = models.CharField(max_length=50, help_text="e.g. Section A, Blue")
    capacity = models.PositiveIntegerField(default=get_default_section_capacity)
    is_active = models.BooleanField(default=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ['grade_level__order', 'name']
        unique_together = ('grade_level', 'academic_year', 'name')

    def __str__(self):
        return f"{self.grade_level.name} - {self.name} ({self.academic_year.name})"


class Subject(BaseModel):
    """Subject model representing taught courses (e.g. Mathematics, English)."""
    name = models.CharField(max_length=100)
    code = models.CharField(max_length=50, unique=True, db_index=True)
    is_active = models.BooleanField(default=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f"{self.name} ({self.code})"


class GradeLevelSubject(BaseModel):
    """Mapping of subjects taught per grade level."""
    grade_level = models.ForeignKey(GradeLevel, on_delete=models.CASCADE, related_name='subjects')
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name='grade_levels')
    is_mandatory = models.BooleanField(default=True)

    class Meta:
        unique_together = ('grade_level', 'subject')

    def __str__(self):
        return f"{self.subject.name} for {self.grade_level.name}"
