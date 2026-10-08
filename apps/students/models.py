import uuid
from django.db import models
from django.db.models import Q, UniqueConstraint
from django.core.exceptions import ValidationError
from django.conf import settings
from simple_history.models import HistoricalRecords
from apps.core.models import BaseModel
from apps.accounts.utils import normalize_phone_number


class AdmissionCounter(models.Model):
    """Atomic counter table for generating sequential admission numbers per year."""
    year = models.PositiveIntegerField(primary_key=True)
    last_sequence = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = 'Admission Counter'
        verbose_name_plural = 'Admission Counters'

    def __str__(self):
        return f"Year {self.year}: Last Seq {self.last_sequence}"


class StudentStatus:
    APPLICANT = 'APPLICANT'
    ACTIVE = 'ACTIVE'
    SUSPENDED = 'SUSPENDED'
    TRANSFERRED = 'TRANSFERRED'
    GRADUATED = 'GRADUATED'
    WITHDRAWN = 'WITHDRAWN'

    CHOICES = [
        (APPLICANT, 'Applicant'),
        (ACTIVE, 'Active'),
        (SUSPENDED, 'Suspended'),
        (TRANSFERRED, 'Transferred'),
        (GRADUATED, 'Graduated'),
        (WITHDRAWN, 'Withdrawn'),
    ]


class Student(BaseModel):
    """Student model storing primary demographic, status, and sensitive medical info."""
    GENDER_CHOICES = [
        ('MALE', 'Male'),
        ('FEMALE', 'Female'),
        ('OTHER', 'Other'),
    ]

    admission_number = models.CharField(
        max_length=50,
        unique=True,
        null=True,
        blank=True,
        db_index=True,
        help_text="Unique admission number assigned on final active/applicant confirmation."
    )
    first_name = models.CharField(max_length=100)
    middle_name = models.CharField(max_length=100, blank=True, default='')
    last_name = models.CharField(max_length=100)
    preferred_name = models.CharField(max_length=100, blank=True, default='')

    date_of_birth = models.DateField()
    gender = models.CharField(max_length=20, choices=GENDER_CHOICES)
    photo = models.ImageField(upload_to='photos/', null=True, blank=True)
    home_address = models.TextField(blank=True, default='')
    previous_school = models.CharField(max_length=255, blank=True, default='')
    admission_date = models.DateField(null=True, blank=True)

    notes = models.TextField(blank=True, default='', help_text="Staff internal notes.")
    medical_alerts = models.TextField(blank=True, default='', help_text="Sensitive medical alerts / allergies.")

    status = models.CharField(max_length=30, choices=StudentStatus.CHOICES, default=StudentStatus.APPLICANT, db_index=True)
    is_archived = models.BooleanField(default=False, db_index=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ['first_name', 'last_name']

    def __str__(self):
        name = f"{self.first_name} {self.last_name}"
        if self.admission_number:
            return f"{name} ({self.admission_number})"
        return f"{name} [Draft]"

    @property
    def get_full_name(self):
        class CallableString(str):
            def __call__(self):
                return str(self)

        if self.middle_name:
            return CallableString(f"{self.first_name} {self.middle_name} {self.last_name}")
        return CallableString(f"{self.first_name} {self.last_name}")

    @property
    def full_name(self):
        return str(self.get_full_name)

    @property
    def has_medical_alert(self):
        return bool(self.medical_alerts and self.medical_alerts.strip())



class StudentStatusChange(BaseModel):
    """Audit log tracking student status transitions."""
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='status_changes')
    old_status = models.CharField(max_length=30, choices=StudentStatus.CHOICES)
    new_status = models.CharField(max_length=30, choices=StudentStatus.CHOICES)
    reason = models.TextField(blank=True, default='')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-timestamp']

    def __str__(self):
        return f"{self.student} status: {self.old_status} -> {self.new_status}"


class Guardian(BaseModel):
    """Guardian model representing parents or legal guardians."""
    full_name = models.CharField(max_length=255)
    phone_number = models.CharField(max_length=30, db_index=True, help_text="E.164 normalized phone number (Shared across siblings).")
    alternate_phone = models.CharField(max_length=30, blank=True, default='')
    email = models.EmailField(null=True, blank=True)
    occupation = models.CharField(max_length=150, blank=True, default='')
    address = models.TextField(blank=True, default='')
    national_id_number = models.CharField(max_length=100, blank=True, default='', help_text="Sensitive national ID number.")

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='guardians')

    history = HistoricalRecords()

    class Meta:
        ordering = ['full_name']

    def __str__(self):
        return f"{self.full_name} ({self.phone_number})"

    def save(self, *args, **kwargs):
        if self.phone_number:
            self.phone_number = normalize_phone_number(self.phone_number)
        if self.alternate_phone:
            try:
                self.alternate_phone = normalize_phone_number(self.alternate_phone)
            except Exception:
                pass
        super().save(*args, **kwargs)


class StudentGuardian(BaseModel):
    """Relationship mapping between Student and Guardian with primary contact constraint."""
    RELATIONSHIP_CHOICES = [
        ('FATHER', 'Father'),
        ('MOTHER', 'Mother'),
        ('UNCLE', 'Uncle'),
        ('AUNT', 'Aunt'),
        ('GUARDIAN', 'Guardian'),
        ('OTHER', 'Other'),
    ]

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='student_guardians')
    guardian = models.ForeignKey(Guardian, on_delete=models.CASCADE, related_name='guardian_students')
    relationship = models.CharField(max_length=50, choices=RELATIONSHIP_CHOICES)
    is_primary_contact = models.BooleanField(default=False)
    is_emergency_contact = models.BooleanField(default=True)
    is_financial_responsible = models.BooleanField(default=False)
    may_pick_up = models.BooleanField(default=True)

    class Meta:
        constraints = [
            UniqueConstraint(fields=['student', 'guardian'], name='unique_student_guardian'),
            UniqueConstraint(fields=['student'], condition=Q(is_primary_contact=True), name='unique_primary_contact_per_student'),
        ]

    def __str__(self):
        return f"{self.guardian.full_name} ({self.relationship}) -> {self.student}"


class EnrollmentStatus:
    ENROLLED = 'ENROLLED'
    COMPLETED = 'COMPLETED'
    REPEATED = 'REPEATED'
    WITHDRAWN = 'WITHDRAWN'
    CANCELLED = 'CANCELLED'

    CHOICES = [
        (ENROLLED, 'Enrolled'),
        (COMPLETED, 'Completed'),
        (REPEATED, 'Repeated'),
        (WITHDRAWN, 'Withdrawn'),
        (CANCELLED, 'Cancelled'),
    ]


class Enrollment(BaseModel):
    """Academic Year enrollment record binding a Student to a Section."""
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='enrollments')
    academic_year = models.ForeignKey('academics.AcademicYear', on_delete=models.PROTECT, related_name='student_enrollments')
    section = models.ForeignKey('academics.Section', on_delete=models.PROTECT, related_name='student_enrollments')
    status = models.CharField(max_length=30, choices=EnrollmentStatus.CHOICES, default=EnrollmentStatus.ENROLLED)

    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)

    capacity_override_reason = models.TextField(blank=True, default='')
    capacity_override_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='capacity_overrides'
    )

    reason = models.TextField(blank=True, default='', help_text="Reason for enrollment or status change.")

    history = HistoricalRecords()

    class Meta:
        ordering = ['-start_date']
        indexes = [
            models.Index(fields=['student', 'status'], name='enroll_student_status_idx'),
            models.Index(fields=['academic_year', 'section', 'status'], name='enroll_yr_sec_status_idx'),
        ]
        constraints = [
            UniqueConstraint(
                fields=['student', 'academic_year'],
                condition=Q(status='ENROLLED'),
                name='unique_active_enrollment_per_year'
            ),
            UniqueConstraint(
                fields=['student'],
                condition=Q(status='ENROLLED'),
                name='unique_active_enrollment_per_student'
            )
        ]

    def __str__(self):
        return f"{self.student} in {self.section} ({self.academic_year.name})"

    def clean(self):
        super().clean()
        if self.section and self.academic_year and self.section.academic_year_id != self.academic_year_id:
            raise ValidationError({'section': "Section academic year must match enrollment academic year."})

        # Service / Model layer validation: A student has exactly one active enrollment across the system at any time
        if self.status == EnrollmentStatus.ENROLLED:
            active_qs = Enrollment.objects.filter(
                student=self.student,
                status=EnrollmentStatus.ENROLLED
            )
            if self.pk:
                active_qs = active_qs.exclude(pk=self.pk)
            if active_qs.exists():
                existing = active_qs.first()
                raise ValidationError(
                    f"Student already has an active enrollment in {existing.section} ({existing.academic_year.name}). "
                    "A student can have at most one active enrollment at any time."
                )

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)



class LifecycleActionType:
    ENROLL = 'ENROLL'
    PROMOTE = 'PROMOTE'
    REPEAT = 'REPEAT'
    SECTION_TRANSFER = 'SECTION_TRANSFER'
    WITHDRAW = 'WITHDRAW'
    TRANSFER_OUT = 'TRANSFER_OUT'
    GRADUATE = 'GRADUATE'
    REINSTATE = 'REINSTATE'
    SUSPEND = 'SUSPEND'
    UNSUSPEND = 'UNSUSPEND'

    CHOICES = [
        (ENROLL, 'Enrollment Created'),
        (PROMOTE, 'Promoted'),
        (REPEAT, 'Repeated Grade'),
        (SECTION_TRANSFER, 'Section Transfer'),
        (WITHDRAW, 'Withdrawn'),
        (TRANSFER_OUT, 'Transferred Out'),
        (GRADUATE, 'Graduated'),
        (REINSTATE, 'Reinstated'),
        (SUSPEND, 'Suspended'),
        (UNSUSPEND, 'Unsuspended'),
    ]


class StudentLifecycleEvent(BaseModel):
    """
    Append-only governance record capturing every lifecycle action performed on a student.
    Immutable: records cannot be updated or deleted once created.
    """
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='lifecycle_events')
    action_type = models.CharField(max_length=30, choices=LifecycleActionType.CHOICES, db_index=True)
    effective_date = models.DateField(db_index=True)
    reason = models.TextField(help_text="Required rationale for governance and compliance.")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='student_lifecycle_actions')
    
    source_enrollment = models.ForeignKey(Enrollment, on_delete=models.SET_NULL, null=True, blank=True, related_name='lifecycle_events_as_source')
    target_enrollment = models.ForeignKey(Enrollment, on_delete=models.SET_NULL, null=True, blank=True, related_name='lifecycle_events_as_target')
    
    source_section = models.ForeignKey('academics.Section', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    target_section = models.ForeignKey('academics.Section', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    
    old_status = models.CharField(max_length=30, choices=StudentStatus.CHOICES, blank=True, default='')
    new_status = models.CharField(max_length=30, choices=StudentStatus.CHOICES, blank=True, default='')
    
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['-effective_date', '-created_at']
        indexes = [
            models.Index(fields=['student', '-effective_date'], name='lifecycle_student_date_idx'),
            models.Index(fields=['action_type', '-effective_date'], name='lifecycle_action_date_idx'),
            models.Index(fields=['-created_at'], name='lifecycle_created_idx'),
        ]

    def __str__(self):
        return f"{self.student} - {self.get_action_type_display()} on {self.effective_date}"

    def save(self, *args, **kwargs):
        if self.pk and StudentLifecycleEvent.objects.filter(pk=self.pk).exists():
            raise PermissionError("StudentLifecycleEvent records are append-only and cannot be modified.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("StudentLifecycleEvent records are append-only and cannot be deleted.")



class CapacityOverrideStatus:
    PENDING = 'PENDING'
    APPROVED = 'APPROVED'
    REJECTED = 'REJECTED'

    CHOICES = [
        (PENDING, 'Pending'),
        (APPROVED, 'Approved'),
        (REJECTED, 'Rejected'),
    ]


class CapacityOverrideRequest(BaseModel):
    """Capacity override request created when a section is at capacity."""
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='capacity_override_requests')
    section = models.ForeignKey('academics.Section', on_delete=models.CASCADE, related_name='capacity_override_requests')
    academic_year = models.ForeignKey('academics.AcademicYear', on_delete=models.CASCADE, related_name='capacity_override_requests')
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='requested_capacity_overrides')
    reason = models.TextField()
    status = models.CharField(max_length=20, choices=CapacityOverrideStatus.CHOICES, default=CapacityOverrideStatus.PENDING, db_index=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name='decided_capacity_overrides')
    decision_note = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"Override request for {self.student} in {self.section} ({self.status})"


class StudentDocument(BaseModel):
    """Private document attachments stored securely outside static/media roots."""
    DOCUMENT_TYPES = [
        ('BIRTH_CERTIFICATE', 'Birth Certificate'),
        ('PREVIOUS_REPORT', 'Previous School Report'),
        ('IMMUNISATION_RECORD', 'Immunisation Record'),
        ('OTHER', 'Other Document'),
    ]

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='documents')
    document_type = models.CharField(max_length=50, choices=DOCUMENT_TYPES)
    file_path = models.CharField(max_length=500, default='', help_text="Relative private storage path (UUID name).")
    original_filename = models.CharField(max_length=255)
    file_size = models.PositiveIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True, default='')
    detected_content_type = models.CharField(max_length=100, blank=True, default='')
    is_archived = models.BooleanField(default=False, db_index=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-uploaded_at']

    def __str__(self):
        return f"{self.get_document_type_display()} for {self.student}"



class PromotionRunStatus:
    COMPLETED = 'COMPLETED'
    ROLLED_BACK = 'ROLLED_BACK'

    CHOICES = [
        (COMPLETED, 'Completed'),
        (ROLLED_BACK, 'Rolled Back'),
    ]


class PromotionOutcome:
    PROMOTE = 'PROMOTE'
    REPEAT = 'REPEAT'
    GRADUATE = 'GRADUATE'
    WITHDRAW = 'WITHDRAW'

    CHOICES = [
        (PROMOTE, 'Promote'),
        (REPEAT, 'Repeat'),
        (GRADUATE, 'Graduate'),
        (WITHDRAW, 'Withdraw'),
    ]


class PromotionDraftStatus:
    OPEN = 'OPEN'
    EXECUTED = 'EXECUTED'
    DISCARDED = 'DISCARDED'

    CHOICES = [
        (OPEN, 'Open'),
        (EXECUTED, 'Executed'),
        (DISCARDED, 'Discarded'),
    ]


class PromotionDraftItemFlag:
    NONE = 'NONE'
    OVERFLOW = 'OVERFLOW'
    NO_SECTION_FOR_GRADE = 'NO_SECTION_FOR_GRADE'
    INVALID = 'INVALID'

    CHOICES = [
        (NONE, 'None'),
        (OVERFLOW, 'Overflow'),
        (NO_SECTION_FOR_GRADE, 'No Section for Grade'),
        (INVALID, 'Invalid'),
    ]


class PromotionRun(BaseModel):
    """Audit log of yearly student promotions."""
    source_year = models.ForeignKey('academics.AcademicYear', on_delete=models.PROTECT, related_name='promotion_source_runs')
    target_year = models.ForeignKey('academics.AcademicYear', on_delete=models.PROTECT, related_name='promotion_target_runs')
    executed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    executed_at = models.DateTimeField(auto_now_add=True)
    summary = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=20,
        choices=PromotionRunStatus.CHOICES,
        default=PromotionRunStatus.COMPLETED,
        db_index=True
    )
    is_rolled_back = models.BooleanField(default=False)
    promoted_count = models.PositiveIntegerField(default=0)
    repeated_count = models.PositiveIntegerField(default=0)
    graduated_count = models.PositiveIntegerField(default=0)
    withdrawn_count = models.PositiveIntegerField(default=0)
    rolled_back_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='rolled_back_promotions'
    )
    rolled_back_at = models.DateTimeField(null=True, blank=True)
    rollback_reason = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-executed_at']
        constraints = [
            UniqueConstraint(
                fields=['source_year', 'target_year'],
                condition=Q(is_rolled_back=False),
                name='unique_active_promotion_run_per_pair'
            )
        ]

    def save(self, *args, **kwargs):
        if self.status == PromotionRunStatus.ROLLED_BACK:
            self.is_rolled_back = True
        elif self.is_rolled_back:
            self.status = PromotionRunStatus.ROLLED_BACK
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Promotion {self.source_year.name} -> {self.target_year.name} ({'Rolled Back' if self.is_rolled_back else 'Active'})"


class PromotionDraft(BaseModel):
    """Draft plan for annual student promotion between two academic years."""
    source_year = models.ForeignKey(
        'academics.AcademicYear',
        on_delete=models.PROTECT,
        related_name='promotion_source_drafts'
    )
    target_year = models.ForeignKey(
        'academics.AcademicYear',
        on_delete=models.PROTECT,
        related_name='promotion_target_drafts'
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='promotion_drafts'
    )
    status = models.CharField(
        max_length=20,
        choices=PromotionDraftStatus.CHOICES,
        default=PromotionDraftStatus.OPEN,
        db_index=True
    )
    world_fingerprint = models.CharField(max_length=64, blank=True, default='')
    executed_run = models.ForeignKey(
        PromotionRun,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='drafts'
    )

    class Meta:
        ordering = ['-created_at']
        constraints = [
            UniqueConstraint(
                fields=['source_year', 'target_year'],
                condition=Q(status='OPEN'),
                name='unique_open_promotion_draft_per_pair'
            )
        ]

    def __str__(self):
        return f"Draft Promotion {self.source_year.name} -> {self.target_year.name} ({self.status})"


class PromotionDraftItem(BaseModel):
    """Proposed promotion outcome for an eligible student within a PromotionDraft."""
    draft = models.ForeignKey(
        PromotionDraft,
        on_delete=models.CASCADE,
        related_name='items'
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.PROTECT,
        related_name='promotion_draft_items'
    )
    source_enrollment = models.ForeignKey(
        Enrollment,
        on_delete=models.PROTECT,
        related_name='promotion_draft_items'
    )
    outcome = models.CharField(
        max_length=30,
        choices=PromotionOutcome.CHOICES,
        default=PromotionOutcome.PROMOTE
    )
    target_section = models.ForeignKey(
        'academics.Section',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='promotion_draft_items'
    )
    is_manual_override = models.BooleanField(default=False)
    override_reason = models.TextField(blank=True, default='')
    flag = models.CharField(
        max_length=30,
        choices=PromotionDraftItemFlag.CHOICES,
        default=PromotionDraftItemFlag.NONE
    )

    class Meta:
        ordering = ['student__last_name', 'student__first_name', 'student__admission_number', 'student__id']
        constraints = [
            UniqueConstraint(
                fields=['draft', 'student'],
                name='unique_draft_item_per_student'
            )
        ]
        indexes = [
            models.Index(fields=['draft', 'outcome'], name='promo_item_draft_outcome_idx'),
            models.Index(fields=['draft', 'flag'], name='promo_item_draft_flag_idx'),
            models.Index(fields=['draft', 'student'], name='promo_item_draft_student_idx'),
        ]

    def __str__(self):
        return f"{self.student} ({self.outcome}) in draft {self.draft_id}"


class PromotionRunItem(BaseModel):
    """Individual student promotion execution record enabling exact audit and rollback."""
    run = models.ForeignKey(
        PromotionRun,
        on_delete=models.PROTECT,
        related_name='items'
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.PROTECT,
        related_name='promotion_run_items'
    )
    outcome = models.CharField(
        max_length=30,
        choices=PromotionOutcome.CHOICES
    )
    source_enrollment = models.ForeignKey(
        Enrollment,
        on_delete=models.PROTECT,
        related_name='promotion_run_source_items'
    )
    source_previous_status = models.CharField(
        max_length=30,
        choices=EnrollmentStatus.CHOICES
    )
    source_previous_end_date = models.DateField(null=True, blank=True)
    target_enrollment = models.ForeignKey(
        Enrollment,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='promotion_run_target_items'
    )
    student_previous_status = models.CharField(
        max_length=30,
        choices=StudentStatus.CHOICES
    )
    student_new_status = models.CharField(
        max_length=30,
        choices=StudentStatus.CHOICES
    )
    status_change = models.ForeignKey(
        StudentStatusChange,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='promotion_run_items'
    )

    class Meta:
        ordering = ['student__last_name', 'student__first_name', 'student__admission_number']
        constraints = [
            UniqueConstraint(
                fields=['run', 'student'],
                name='unique_run_item_per_student'
            )
        ]
        indexes = [
            models.Index(fields=['run', 'outcome'], name='promo_run_item_outcome_idx'),
            models.Index(fields=['run', 'student'], name='promo_run_item_student_idx'),
        ]

    def __str__(self):
        return f"{self.student} ({self.outcome}) in run {self.run_id}"
