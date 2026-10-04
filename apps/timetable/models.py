from django.db import models
from django.db.models import Q, UniqueConstraint, F, Value
from django.core.exceptions import ValidationError
from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateTimeRangeField, RangeOperators
from simple_history.models import HistoricalRecords

from apps.core.models import BaseModel
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject, GradeLevelSubject
from apps.staff.models import StaffMember


class TimeRange(models.Func):
    """
    Constructs a tsrange using the PostgreSQL immutable function timerange(start, end, bounds).
    Defined as: tsrange('2000-01-01'::date + start_time, '2000-01-01'::date + end_time, bounds).
    """
    function = 'timerange'
    output_field = DateTimeRangeField()

    def __init__(self, start_field, end_field, bounds='[)'):
        super().__init__(F(start_field), F(end_field), Value(bounds))


class TeachingDay(BaseModel):
    """Represents a day of the week and whether teaching/lessons take place on it."""
    WEEKDAY_CHOICES = [
        (0, 'Monday'),
        (1, 'Tuesday'),
        (2, 'Wednesday'),
        (3, 'Thursday'),
        (4, 'Friday'),
        (5, 'Saturday'),
        (6, 'Sunday'),
    ]
    WEEKDAY_NAMES = dict(WEEKDAY_CHOICES)

    weekday = models.SmallIntegerField(unique=True, choices=WEEKDAY_CHOICES)
    is_teaching = models.BooleanField(default=False)
    order = models.PositiveSmallIntegerField(default=0)

    history = HistoricalRecords()

    class Meta:
        ordering = ['order', 'weekday']

    def __str__(self):
        status = "Teaching" if self.is_teaching else "Non-teaching"
        return f"{self.get_weekday_display()} ({status})"

    @property
    def name(self):
        return self.get_weekday_display()


class PeriodKind(models.TextChoices):
    LESSON = 'LESSON', 'Lesson'
    BREAK = 'BREAK', 'Break'


class Period(BaseModel):
    """Represents a scheduled period (Lesson or Break) within a school Shift."""
    shift = models.ForeignKey(Shift, on_delete=models.PROTECT, related_name='periods')
    name = models.CharField(max_length=50, help_text="e.g. Period 1, Morning Break")
    order = models.PositiveIntegerField(help_text="Sequence order within the shift")
    start_time = models.TimeField()
    end_time = models.TimeField()
    kind = models.CharField(max_length=10, choices=PeriodKind.choices, default=PeriodKind.LESSON)
    is_active = models.BooleanField(default=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ['shift__order', 'order']
        constraints = [
            UniqueConstraint(
                fields=['shift', 'order'],
                condition=Q(is_active=True),
                name='unique_active_shift_period_order'
            ),
            ExclusionConstraint(
                name='prevent_period_time_overlap',
                expressions=[
                    ('shift', RangeOperators.EQUAL),
                    (TimeRange('start_time', 'end_time', '[)'), RangeOperators.OVERLAPS),
                ],
                condition=Q(is_active=True)
            ),
        ]

    def __str__(self):
        return f"{self.shift.name} - {self.name} ({self.start_time.strftime('%H:%M')} - {self.end_time.strftime('%H:%M')})"

    def clean(self):
        super().clean()
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValidationError({'end_time': "Period end time must be later than start time."})

        if hasattr(self, 'shift') and self.shift:
            if not self.shift.start_time or not self.shift.end_time:
                raise ValidationError({
                    'shift': f"Shift '{self.shift.name}' does not have start and end times configured."
                })
            if self.start_time and self.start_time < self.shift.start_time:
                raise ValidationError({
                    'start_time': f"Period start time ({self.start_time}) cannot be earlier than shift start time ({self.shift.start_time})."
                })
            if self.end_time and self.end_time > self.shift.end_time:
                raise ValidationError({
                    'end_time': f"Period end time ({self.end_time}) cannot be later than shift end time ({self.shift.end_time})."
                })

        if hasattr(self, 'shift') and self.shift and self.order is not None and self.is_active:
            qs = Period.objects.filter(shift=self.shift, order=self.order, is_active=True)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            if qs.exists():
                raise ValidationError({'order': f"A period with order {self.order} already exists for this shift."})

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class SubjectWeeklyLoad(BaseModel):
    """Defines the target number of periods per week for a subject in a grade level."""
    grade_level = models.ForeignKey(GradeLevel, on_delete=models.PROTECT, related_name='subject_weekly_loads')
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name='weekly_loads')
    periods_per_week = models.PositiveIntegerField(default=1)
    is_active = models.BooleanField(default=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ['grade_level__order', 'subject__name']
        constraints = [
            UniqueConstraint(
                fields=['grade_level', 'subject'],
                condition=Q(is_active=True),
                name='unique_active_grade_level_subject_load'
            )
        ]

    def __str__(self):
        return f"{self.grade_level.name} - {self.subject.name}: {self.periods_per_week} periods/wk"

    def clean(self):
        super().clean()
        if self.periods_per_week is not None and self.periods_per_week <= 0:
            raise ValidationError({'periods_per_week': "Periods per week must be at least 1."})

        if hasattr(self, 'grade_level') and hasattr(self, 'subject'):
            if self.grade_level_id and self.subject_id:
                if not GradeLevelSubject.objects.filter(grade_level=self.grade_level, subject=self.subject).exists():
                    raise ValidationError({
                        'subject': f"Subject '{self.subject.name}' is not taught in grade '{self.grade_level.name}'."
                    })
                if self.is_active:
                    qs = SubjectWeeklyLoad.objects.filter(grade_level=self.grade_level, subject=self.subject, is_active=True)
                    if self.pk:
                        qs = qs.exclude(pk=self.pk)
                    if qs.exists():
                        raise ValidationError({'subject': f"Weekly load for '{self.subject.name}' in '{self.grade_level.name}' already exists."})

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class TimetableEntry(BaseModel):
    """
    Represents an active placement of a Subject in a Section's timetable on a specific Weekday & Period.
    The Teacher (staff) is taken from the section's active SubjectTeacherAssignment.
    """
    section = models.ForeignKey(Section, on_delete=models.PROTECT, related_name='timetable_entries')
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name='timetable_entries')
    period = models.ForeignKey(Period, on_delete=models.PROTECT, related_name='timetable_entries')
    weekday = models.SmallIntegerField(choices=TeachingDay.WEEKDAY_CHOICES)
    staff = models.ForeignKey(StaffMember, on_delete=models.PROTECT, related_name='timetable_entries')
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_timetable_entries'
    )

    # Denormalized copies for performant PostgreSQL ExclusionConstraints
    academic_year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name='timetable_entries')
    start_time = models.TimeField()
    end_time = models.TimeField()

    history = HistoricalRecords()

    class Meta:
        ordering = ['weekday', 'start_time']
        constraints = [
            UniqueConstraint(
                fields=['section', 'weekday', 'period'],
                condition=Q(is_active=True),
                name='unique_active_entry_section_weekday_period'
            ),
            ExclusionConstraint(
                name='prevent_section_time_overlap',
                expressions=[
                    ('section', RangeOperators.EQUAL),
                    ('weekday', RangeOperators.EQUAL),
                    (TimeRange('start_time', 'end_time', '[)'), RangeOperators.OVERLAPS),
                ],
                condition=Q(is_active=True)
            ),
            ExclusionConstraint(
                name='prevent_teacher_double_booking',
                expressions=[
                    ('staff', RangeOperators.EQUAL),
                    ('academic_year', RangeOperators.EQUAL),
                    ('weekday', RangeOperators.EQUAL),
                    (TimeRange('start_time', 'end_time', '[)'), RangeOperators.OVERLAPS),
                ],
                condition=Q(is_active=True)
            ),
        ]
        indexes = [
            models.Index(fields=['section', 'is_active'], name='tt_entry_sec_act_idx'),
            models.Index(fields=['staff', 'academic_year', 'weekday', 'is_active'], name='tt_entry_stf_yr_wk_idx'),
            models.Index(fields=['period'], name='tt_entry_period_idx'),
            models.Index(fields=['subject'], name='tt_entry_subject_idx'),
        ]

    def __str__(self):
        day_name = dict(TeachingDay.WEEKDAY_CHOICES).get(self.weekday, str(self.weekday))
        return f"{self.section} - {day_name} {self.period.name}: {self.subject.name} ({self.staff.full_name})"
