from datetime import date
from django.db import models, transaction
from django.db.models import Q, UniqueConstraint
from django.core.exceptions import ValidationError
from django.conf import settings
from simple_history.models import HistoricalRecords

from apps.core.models import BaseModel
from apps.accounts.permissions import RoleCode


class StaffCategory(BaseModel):
    """Configurable category for staff positions (e.g. Teaching, Administrative, Support)."""
    name = models.CharField(max_length=100, unique=True)
    code = models.CharField(max_length=50, unique=True, db_index=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=1)

    history = HistoricalRecords()

    class Meta:
        ordering = ['order', 'name']
        verbose_name = 'Staff Category'
        verbose_name_plural = 'Staff Categories'

    def __str__(self):
        return self.name

    def __eq__(self, other):
        if isinstance(other, (str, PositionCategory)):
            return self.code == str(other)
        return super().__eq__(other)

    def __hash__(self):
        return super().__hash__()


class PositionCategory(models.TextChoices):
    TEACHING = 'TEACHING', 'Teaching'
    ADMINISTRATIVE = 'ADMINISTRATIVE', 'Administrative'
    SUPPORT = 'SUPPORT', 'Support'


class StaffEmploymentType(models.TextChoices):
    FULL_TIME = 'FULL_TIME', 'Full Time'
    PART_TIME = 'PART_TIME', 'Part Time'
    CONTRACT = 'CONTRACT', 'Contract'
    VOLUNTEER = 'VOLUNTEER', 'Volunteer'


class StaffStatus(models.TextChoices):
    ACTIVE = 'ACTIVE', 'Active'
    ON_LEAVE = 'ON_LEAVE', 'On Leave'
    SUSPENDED = 'SUSPENDED', 'Suspended'
    RESIGNED = 'RESIGNED', 'Resigned'
    TERMINATED = 'TERMINATED', 'Terminated'


# Deprecated alias for backwards compatibility
StaffStatus.LEFT = StaffStatus.RESIGNED


class SeparationReason(models.TextChoices):
    RESIGNED = 'RESIGNED', 'Resigned'
    TERMINATED = 'TERMINATED', 'Terminated'
    RETIRED = 'RETIRED', 'Retired'
    CONTRACT_ENDED = 'CONTRACT_ENDED', 'Contract Ended'


class PositionQuerySet(models.QuerySet):
    def filter(self, *args, **kwargs):
        if 'category' in kwargs and isinstance(kwargs['category'], (str, PositionCategory)):
            code = str(kwargs['category']).upper()
            cat = StaffCategory.objects.filter(code=code).first()
            if not cat:
                cat, _ = StaffCategory.objects.get_or_create(
                    code=code,
                    defaults={'name': code.capitalize(), 'order': 1}
                )
            kwargs['category'] = cat
        return super().filter(*args, **kwargs)


class PositionManager(models.Manager.from_queryset(PositionQuerySet)):
    def create(self, **kwargs):
        if 'category' in kwargs and isinstance(kwargs['category'], (str, PositionCategory)):
            code = str(kwargs['category']).upper()
            cat = StaffCategory.objects.filter(code=code).first()
            if not cat:
                cat, _ = StaffCategory.objects.get_or_create(
                    code=code,
                    defaults={'name': code.capitalize(), 'order': 1}
                )
            kwargs['category'] = cat
        return super().create(**kwargs)


class Position(BaseModel):
    """Position model representing staff roles in school, linked to a configurable StaffCategory."""
    ROLE_CHOICES = [
        (RoleCode.TEACHER, 'Teacher'),
        (RoleCode.HEAD_TEACHER, 'Head Teacher'),
        (RoleCode.REGISTRAR, 'Registrar'),
        (RoleCode.ACCOUNTANT, 'Accountant'),
    ]

    title = models.CharField(max_length=100, unique=True)
    category = models.ForeignKey(StaffCategory, on_delete=models.PROTECT, related_name='positions')
    default_role_code = models.CharField(max_length=50, null=True, blank=True, choices=ROLE_CHOICES)
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=1)

    objects = PositionManager()
    history = HistoricalRecords()

    class Meta:
        ordering = ['order', 'title']

    def __init__(self, *args, **kwargs):
        if 'category' in kwargs and isinstance(kwargs['category'], (str, PositionCategory)):
            code = str(kwargs['category']).upper()
            cat = StaffCategory.objects.filter(code=code).first()
            if not cat:
                cat, _ = StaffCategory.objects.get_or_create(
                    code=code,
                    defaults={'name': code.capitalize(), 'order': 1}
                )
            kwargs['category'] = cat
        super().__init__(*args, **kwargs)

    def __setattr__(self, name, value):
        if name == 'category' and isinstance(value, (str, PositionCategory)):
            code = str(value).upper()
            cat = StaffCategory.objects.filter(code=code).first()
            if not cat:
                cat, _ = StaffCategory.objects.get_or_create(
                    code=code,
                    defaults={'name': code.capitalize(), 'order': 1}
                )
            value = cat
        super().__setattr__(name, value)

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if self.default_role_code == RoleCode.ADMIN:
            raise ValidationError({'default_role_code': "Position default role cannot be ADMIN."})


class StaffCounter(models.Model):
    """Year-keyed sequence counter for generating atomic, unique staff numbers."""
    year = models.PositiveIntegerField(unique=True)
    last_sequence = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-year']

    def __str__(self):
        return f"{self.year}: {self.last_sequence}"

    @classmethod
    def next_staff_number(cls, year=None):
        if year is None:
            year = date.today().year

        with transaction.atomic():
            counter, _ = cls.objects.select_for_update().get_or_create(
                year=year,
                defaults={'last_sequence': 0}
            )
            counter.last_sequence += 1
            counter.save()
            fmt = getattr(settings, 'STAFF_NUMBER_FORMAT', 'STF-{year}-{seq:04d}')
            return fmt.format(year=year, seq=counter.last_sequence)


class StaffMember(BaseModel):
    """Staff member profile covering teaching, administrative, and support personnel."""
    GENDER_CHOICES = [
        ('MALE', 'Male'),
        ('FEMALE', 'Female'),
        ('OTHER', 'Other'),
    ]

    staff_number = models.CharField(max_length=50, unique=True, db_index=True)
    first_name = models.CharField(max_length=100)
    middle_name = models.CharField(max_length=100, blank=True)
    last_name = models.CharField(max_length=100, db_index=True)
    preferred_name = models.CharField(max_length=100, blank=True)
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES)
    date_of_birth = models.DateField(null=True, blank=True)
    national_id_number = models.CharField(max_length=100, blank=True)  # Sensitive
    phone_number = models.CharField(max_length=30, db_index=True)  # Required, normalized E.164
    alternate_phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    home_address = models.TextField(blank=True)
    photo = models.CharField(max_length=500, blank=True)  # Secured private path

    # Emergency Contact (Sensitive)
    emergency_contact_name = models.CharField(max_length=100, blank=True)
    emergency_contact_phone = models.CharField(max_length=30, blank=True)
    emergency_contact_relationship = models.CharField(max_length=50, blank=True)

    internal_notes = models.TextField(blank=True)  # Sensitive
    qualification = models.TextField(blank=True)  # Free text

    position = models.ForeignKey(Position, on_delete=models.PROTECT, related_name='staff_members')
    employment_type = models.CharField(
        max_length=20,
        choices=StaffEmploymentType.choices,
        default=StaffEmploymentType.FULL_TIME
    )
    hire_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)

    shifts = models.ManyToManyField('academics.Shift', blank=True, related_name='staff_members')
    specialisations = models.ManyToManyField('academics.Subject', blank=True, related_name='specialised_staff')

    status = models.CharField(
        max_length=20,
        choices=StaffStatus.choices,
        default=StaffStatus.ACTIVE,
        db_index=True
    )
    separation_reason = models.CharField(
        max_length=30,
        null=True,
        blank=True,
        choices=SeparationReason.choices
    )

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='staff_member'
    )

    history = HistoricalRecords()

    class Meta:
        ordering = ['last_name', 'first_name']
        constraints = [
            UniqueConstraint(
                fields=['user'],
                condition=Q(user__isnull=False),
                name='unique_user_per_staff_member'
            ),
        ]
        indexes = [
            models.Index(fields=['status']),
            models.Index(fields=['position']),
            models.Index(fields=['last_name']),
            models.Index(fields=['staff_number']),
            models.Index(fields=['phone_number']),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.staff_number})"

    @property
    def full_name(self):
        parts = [self.first_name, self.middle_name, self.last_name]
        return " ".join(p for p in parts if p).strip()

    @property
    def display_name(self):
        return self.preferred_name or self.full_name

    @property
    def category(self):
        return self.position.category if self.position else None

    @property
    def active_shift_assignments(self):
        return self.shift_assignments.filter(is_active=True).select_related('shift')

    @property
    def active_shifts(self):
        return [sa.shift for sa in self.active_shift_assignments]

    @property
    def shift_display(self):
        active_shifts = list(self.active_shifts)
        if not active_shifts:
            active_shifts = list(self.shifts.all())
        if not active_shifts:
            return "None"
        return " & ".join(s.name for s in sorted(active_shifts, key=lambda s: s.order))


class StaffShiftAssignment(BaseModel):
    """Historical shift assignment for a staff member (Morning, Afternoon, Both)."""
    staff = models.ForeignKey(StaffMember, on_delete=models.CASCADE, related_name='shift_assignments')
    shift = models.ForeignKey('academics.Shift', on_delete=models.PROTECT, related_name='staff_shift_assignments')
    start_date = models.DateField(default=date.today)
    end_date = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ['-start_date', 'shift__order']
        constraints = [
            UniqueConstraint(
                fields=['staff', 'shift'],
                condition=Q(is_active=True),
                name='unique_active_shift_per_staff'
            ),
        ]

    def __str__(self):
        return f"{self.staff.full_name} - {self.shift.name} ({'Active' if self.is_active else 'Inactive'})"


class StaffStatusChange(models.Model):
    """Immutable log of staff member status changes."""
    staff = models.ForeignKey(StaffMember, on_delete=models.PROTECT, related_name='status_changes')
    old_status = models.CharField(max_length=20)
    new_status = models.CharField(max_length=20)
    reason = models.TextField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='staff_status_changes_made')
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-timestamp']

    def __str__(self):
        return f"{self.staff.staff_number}: {self.old_status} -> {self.new_status} at {self.timestamp}"


class ClassTeacherAssignment(BaseModel):
    """Assignment of a teacher as the primary class teacher of a section."""
    section = models.ForeignKey('academics.Section', on_delete=models.PROTECT, related_name='class_teacher_assignments')
    staff = models.ForeignKey(StaffMember, on_delete=models.PROTECT, related_name='class_teacher_assignments')
    academic_year = models.ForeignKey('academics.AcademicYear', on_delete=models.PROTECT, related_name='class_teacher_assignments')
    shift = models.ForeignKey('academics.Shift', on_delete=models.PROTECT, related_name='class_teacher_assignments')
    start_date = models.DateField(default=date.today)
    end_date = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='created_class_teacher_assignments')

    history = HistoricalRecords()

    class Meta:
        ordering = ['-start_date', 'section']
        constraints = [
            UniqueConstraint(
                fields=['section'],
                condition=Q(is_active=True),
                name='unique_active_class_teacher_per_section'
            ),
            UniqueConstraint(
                fields=['staff', 'academic_year', 'shift'],
                condition=Q(is_active=True),
                name='unique_active_class_teacher_per_staff_year_shift'
            ),
        ]
        indexes = [
            models.Index(fields=['section', 'staff', 'is_active']),
            models.Index(fields=['staff', 'academic_year', 'shift', 'is_active']),
        ]

    def __str__(self):
        return f"Class Teacher: {self.staff.full_name} for {self.section}"

    def save(self, *args, **kwargs):
        if self.section:
            if not self.academic_year_id:
                self.academic_year = self.section.academic_year
            if not self.shift_id:
                self.shift = self.section.shift
        super().save(*args, **kwargs)


class SubjectTeacherAssignment(BaseModel):
    """Assignment of a teacher to teach a subject in a specific section."""
    section = models.ForeignKey('academics.Section', on_delete=models.PROTECT, related_name='subject_teacher_assignments')
    subject = models.ForeignKey('academics.Subject', on_delete=models.PROTECT, related_name='teacher_assignments')
    staff = models.ForeignKey(StaffMember, on_delete=models.PROTECT, related_name='subject_teacher_assignments')
    start_date = models.DateField(default=date.today)
    end_date = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='created_subject_teacher_assignments')

    history = HistoricalRecords()

    class Meta:
        ordering = ['-start_date', 'section', 'subject']
        constraints = [
            UniqueConstraint(
                fields=['section', 'subject'],
                condition=Q(is_active=True),
                name='unique_active_teacher_per_section_subject'
            ),
        ]
        indexes = [
            models.Index(fields=['section', 'staff', 'is_active']),
        ]

    def __str__(self):
        return f"Subject Teacher: {self.staff.full_name} for {self.subject.name} in {self.section}"


class StaffDocument(BaseModel):
    """Uploaded private document for a staff member (Contract, Certificates, ID copy, etc.)."""
    DOCUMENT_TYPES = [
        ('CONTRACT', 'Employment Contract'),
        ('CERTIFICATE', 'Academic / Professional Certificate'),
        ('ID_COPY', 'National ID / Passport Copy'),
        ('RESUME', 'Resume / Curriculum Vitae'),
        ('POLICE_CLEARANCE', 'Police Clearance / Background Check'),
        ('OTHER', 'Other Document'),
    ]

    staff = models.ForeignKey(StaffMember, on_delete=models.CASCADE, related_name='documents')
    document_type = models.CharField(max_length=30, choices=DOCUMENT_TYPES)
    file_path = models.CharField(max_length=500)
    file_name = models.CharField(max_length=255)
    original_filename = models.CharField(max_length=255)
    file_size = models.PositiveIntegerField(help_text="File size in bytes")
    mime_type = models.CharField(max_length=100)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name='uploaded_staff_documents'
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)
    is_archived = models.BooleanField(default=False)
    archived_at = models.DateTimeField(null=True, blank=True)
    archived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='archived_staff_documents'
    )

    class Meta:
        ordering = ['-uploaded_at']

    def __str__(self):
        return f"{self.staff.staff_number} - {self.get_document_type_display()} ({self.original_filename})"
