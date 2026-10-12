import uuid
from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.models import BaseModel
from .models import StaffSessionStatus


class StaffAttendanceStatus(models.TextChoices):
    UNMARKED = 'UNMARKED', 'Unmarked'
    PRESENT = 'PRESENT', 'Present'
    LATE = 'LATE', 'Late'
    ABSENT = 'ABSENT', 'Absent'
    EXCUSED = 'EXCUSED', 'Excused'
    ON_LEAVE = 'ON_LEAVE', 'On Leave'


class StaffAttendanceSession(BaseModel):
    """Daily attendance register session for a shift."""
    date = models.DateField(db_index=True)
    shift = models.ForeignKey(
        'academics.Shift',
        on_delete=models.PROTECT,
        related_name='staff_attendance_sessions'
    )
    status = models.CharField(
        max_length=20,
        choices=[
            (StaffSessionStatus.OPEN, 'Open'),
            (StaffSessionStatus.SUBMITTED, 'Submitted'),
        ],
        default=StaffSessionStatus.OPEN,
        db_index=True
    )
    is_special_day = models.BooleanField(default=False)
    special_day_reason = models.CharField(max_length=255, blank=True, default='')
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='opened_staff_attendance_sessions'
    )
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='submitted_staff_attendance_sessions'
    )
    submitted_at = models.DateTimeField(null=True, blank=True)

    # Denormalized counters maintained by services in the same transaction
    roster_count = models.PositiveIntegerField(default=0)
    present_count = models.PositiveIntegerField(default=0)
    late_count = models.PositiveIntegerField(default=0)
    absent_count = models.PositiveIntegerField(default=0)
    excused_count = models.PositiveIntegerField(default=0)
    on_leave_count = models.PositiveIntegerField(default=0)
    unmarked_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-date', 'shift']
        constraints = [
            models.UniqueConstraint(
                fields=['date', 'shift'],
                name='unique_staff_session_date_shift'
            ),
            models.CheckConstraint(
                condition=models.Q(is_special_day=False) | (
                    ~models.Q(special_day_reason='') & models.Q(special_day_reason__isnull=False)
                ),
                name='staff_session_special_day_reason_required'
            ),
        ]
        indexes = [
            models.Index(fields=['date'], name='staff_att_sess_date_idx'),
            models.Index(fields=['shift', 'date'], name='staff_att_sess_sh_dt_idx'),
            models.Index(fields=['status', 'date'], name='staff_att_sess_st_dt_idx'),
        ]

    def __str__(self):
        special_str = " (Special)" if self.is_special_day else ""
        return f"Staff {self.shift.name} - {self.date}{special_str} ({self.status})"


class StaffAttendanceRecord(BaseModel):
    """Individual staff attendance mark for a session."""
    session = models.ForeignKey(
        StaffAttendanceSession,
        on_delete=models.PROTECT,
        related_name='records'
    )
    staff = models.ForeignKey(
        'staff.StaffMember',
        on_delete=models.PROTECT,
        related_name='attendance_records'
    )
    status = models.CharField(
        max_length=20,
        choices=StaffAttendanceStatus.choices,
        default=StaffAttendanceStatus.UNMARKED,
        db_index=True
    )
    check_in_time = models.TimeField(null=True, blank=True)
    note = models.TextField(blank=True, default='')
    marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='marked_staff_attendance_records'
    )
    marked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['staff__last_name', 'staff__first_name']
        constraints = [
            models.UniqueConstraint(
                fields=['session', 'staff'],
                name='unique_session_staff_attendance'
            ),
            models.CheckConstraint(
                condition=~models.Q(status=StaffAttendanceStatus.EXCUSED) | (
                    ~models.Q(note='') & models.Q(note__isnull=False)
                ),
                name='staff_attendance_excused_note_required'
            ),
            models.CheckConstraint(
                condition=models.Q(check_in_time__isnull=True) | models.Q(
                    status__in=[StaffAttendanceStatus.PRESENT, StaffAttendanceStatus.LATE]
                ),
                name='staff_attendance_check_in_time_valid_statuses'
            ),
        ]
        indexes = [
            models.Index(fields=['staff', 'session'], name='staff_att_rec_stf_sess_idx'),
            models.Index(fields=['session', 'status'], name='staff_att_rec_sess_stat_idx'),
        ]

    def __str__(self):
        return f"{self.staff} - {self.session.date} ({self.session.shift.name}): {self.status}"


class StaffAttendanceCorrection(models.Model):
    """Append-only audit trail for corrections made to staff attendance records after submission."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    record = models.ForeignKey(
        StaffAttendanceRecord,
        on_delete=models.PROTECT,
        related_name='corrections'
    )
    old_status = models.CharField(max_length=20, choices=StaffAttendanceStatus.choices)
    new_status = models.CharField(max_length=20, choices=StaffAttendanceStatus.choices)
    old_note = models.TextField(blank=True, default='')
    new_note = models.TextField(blank=True, default='')
    old_check_in_time = models.TimeField(null=True, blank=True)
    new_check_in_time = models.TimeField(null=True, blank=True)
    reason = models.TextField()
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='staff_attendance_corrections'
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Staff Attendance Correction'
        verbose_name_plural = 'Staff Attendance Corrections'

    def __str__(self):
        return f"Correction on {self.record} by {self.actor}: {self.old_status} -> {self.new_status}"

    def save(self, *args, **kwargs):
        if self.pk and StaffAttendanceCorrection.objects.filter(pk=self.pk).exists():
            raise PermissionError("StaffAttendanceCorrection records are append-only and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("StaffAttendanceCorrection records are append-only and cannot be deleted.")
