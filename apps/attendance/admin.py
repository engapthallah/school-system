from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import (
    SchoolClosure, AttendanceSession, AttendanceRecord, AttendanceCorrection,
    StaffAttendanceSession, StaffAttendanceRecord, StaffAttendanceCorrection
)


class ReadOnlyAdminMixin:
    """Disallows add, change, and delete actions in the Django admin."""
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_actions(self, request):
        actions = super().get_actions(request)
        if 'delete_selected' in actions:
            del actions['delete_selected']
        return actions


@admin.register(SchoolClosure)
class SchoolClosureAdmin(ReadOnlyAdminMixin, SimpleHistoryAdmin):
    list_display = ('start_date', 'end_date', 'reason', 'shift', 'is_active', 'created_by')
    list_filter = ('is_active', 'shift')
    ordering = ('-start_date',)


@admin.register(AttendanceSession)
class AttendanceSessionAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        'section', 'date', 'status', 'taken_by_staff', 'on_behalf',
        'roster_count', 'present_count', 'absent_count', 'late_count', 'excused_count'
    )
    list_filter = ('status', 'date')
    search_fields = ('section__name',)
    ordering = ('-date', 'section')


@admin.register(AttendanceRecord)
class AttendanceRecordAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('session', 'student', 'status', 'marked_by', 'marked_at')
    list_filter = ('status', 'session__date')
    search_fields = ('student__first_name', 'student__last_name', 'student__admission_number')
    ordering = ('-marked_at',)


@admin.register(AttendanceCorrection)
class AttendanceCorrectionAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('record', 'old_status', 'new_status', 'actor', 'created_at')
    list_filter = ('old_status', 'new_status')
    search_fields = ('reason', 'actor__username')
    ordering = ('-created_at',)


@admin.register(StaffAttendanceSession)
class StaffAttendanceSessionAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        'shift', 'date', 'status', 'is_special_day',
        'roster_count', 'present_count', 'late_count', 'absent_count',
        'excused_count', 'on_leave_count', 'unmarked_count'
    )
    list_filter = ('status', 'shift', 'is_special_day', 'date')
    ordering = ('-date', 'shift')


@admin.register(StaffAttendanceRecord)
class StaffAttendanceRecordAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('session', 'staff', 'status', 'check_in_time', 'marked_by', 'marked_at')
    list_filter = ('status', 'session__shift', 'session__date')
    search_fields = ('staff__first_name', 'staff__last_name', 'staff__staff_number')
    ordering = ('-marked_at',)


@admin.register(StaffAttendanceCorrection)
class StaffAttendanceCorrectionAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('record', 'old_status', 'new_status', 'actor', 'created_at')
    list_filter = ('old_status', 'new_status')
    search_fields = ('reason', 'actor__username')
    ordering = ('-created_at',)

