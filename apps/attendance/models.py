import uuid
from django.conf import settings
from django.db import models
from django.utils import timezone
from simple_history.models import HistoricalRecords

from apps.core.models import BaseModel


class AttendanceStatus(models.TextChoices):
    PRESENT = 'PRESENT', 'Present'
    ABSENT = 'ABSENT', 'Absent'
    LATE = 'LATE', 'Late'
    EXCUSED = 'EXCUSED', 'Excused'


class SessionStatus(models.TextChoices):
    OPEN = 'OPEN', 'Open'
    SUBMITTED = 'SUBMITTED', 'Submitted'


class SchoolClosure(BaseModel):
    """Represents school closures (e.g. public holidays, emergencies).

    Can apply to all shifts (shift=None) or a specific shift.
    """
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.CharField(max_length=255)
    shift = models.ForeignKey(
        'academics.Shift',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='school_closures'
    )
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_school_closures'
    )

    history = HistoricalRecords()

    class Meta:
        ordering = ['-start_date', '-created_at']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F('start_date')),
                name='school_closure_end_date_gte_start_date'
            )
        ]

    def __str__(self):
        shift_str = self.shift.name if self.shift else "All Shifts"
        return f"Closure ({shift_str}): {self.start_date} to {self.end_date} - {self.reason}"


class AttendanceSession(BaseModel):
    """Daily attendance register session for a section."""
    section = models.ForeignKey(
        'academics.Section',
        on_delete=models.PROTECT,
        related_name='attendance_sessions'
    )
    date = models.DateField(db_index=True)
    status = models.CharField(
        max_length=20,
        choices=SessionStatus.choices,
        default=SessionStatus.OPEN,
        db_index=True
    )
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='opened_attendance_sessions'
    )
    taken_by_staff = models.ForeignKey(
        'staff.StaffMember',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='taken_attendance_sessions'
    )
    on_behalf = models.BooleanField(default=False)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='submitted_attendance_sessions'
    )
    submitted_at = models.DateTimeField(null=True, blank=True)

    # Denormalized counters maintained inside transactions for fast reporting
    roster_count = models.PositiveIntegerField(default=0)
    present_count = models.PositiveIntegerField(default=0)
    absent_count = models.PositiveIntegerField(default=0)
    late_count = models.PositiveIntegerField(default=0)
    excused_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-date', 'section']
        constraints = [
            models.UniqueConstraint(
                fields=['section', 'date'],
                name='unique_section_attendance_session_date'
            )
        ]
        indexes = [
            models.Index(fields=['date'], name='att_session_date_idx'),
            models.Index(fields=['section', 'date'], name='att_session_sec_date_idx'),
            models.Index(fields=['status', 'date'], name='att_session_status_date_idx'),
        ]

    def __str__(self):
        return f"{self.section.name} - {self.date} ({self.status})"


class AttendanceRecord(BaseModel):
    """Individual student attendance mark for a session."""
    session = models.ForeignKey(
        AttendanceSession,
        on_delete=models.PROTECT,
        related_name='records'
    )
    student = models.ForeignKey(
        'students.Student',
        on_delete=models.PROTECT,
        related_name='attendance_records'
    )
    status = models.CharField(
        max_length=20,
        choices=AttendanceStatus.choices,
        default=AttendanceStatus.PRESENT,
        db_index=True
    )
    note = models.TextField(blank=True, default='')
    marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='marked_attendance_records'
    )
    marked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['student__last_name', 'student__first_name']
        constraints = [
            models.UniqueConstraint(
                fields=['session', 'student'],
                name='unique_session_student_attendance'
            )
        ]
        indexes = [
            models.Index(fields=['student', 'session'], name='att_rec_student_session_idx'),
            models.Index(fields=['session', 'status'], name='att_rec_session_status_idx'),
        ]

    def __str__(self):
        return f"{self.student} - {self.session.date}: {self.status}"


class AttendanceCorrection(models.Model):
    """Append-only audit trail for corrections made to attendance records after submission."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    record = models.ForeignKey(
        AttendanceRecord,
        on_delete=models.PROTECT,
        related_name='corrections'
    )
    old_status = models.CharField(max_length=20, choices=AttendanceStatus.choices)
    new_status = models.CharField(max_length=20, choices=AttendanceStatus.choices)
    old_note = models.TextField(blank=True, default='')
    new_note = models.TextField(blank=True, default='')
    reason = models.TextField()
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='attendance_corrections'
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Attendance Correction'
        verbose_name_plural = 'Attendance Corrections'

    def __str__(self):
        return f"Correction on {self.record} by {self.actor}: {self.old_status} -> {self.new_status}"

    def save(self, *args, **kwargs):
        if self.pk and AttendanceCorrection.objects.filter(pk=self.pk).exists():
            raise PermissionError("AttendanceCorrection records are append-only and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("AttendanceCorrection records are append-only and cannot be deleted.")


# Import staff attendance models so Django registers them
from .staff_models import (  # noqa: F401
    StaffAttendanceStatus,
    StaffAttendanceSession,
    StaffAttendanceRecord,
    StaffAttendanceCorrection,
)
