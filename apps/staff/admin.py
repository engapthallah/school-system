from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin
from apps.staff.models import (
    Position, StaffCounter, StaffMember, StaffStatusChange,
    ClassTeacherAssignment, SubjectTeacherAssignment
)


class ReadOnlyAdminMixin:
    """Read-only mixin disallowing add, change, and delete in Django admin."""
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_actions(self, request):
        if request is None:
            return {}
        actions = super().get_actions(request)
        if 'delete_selected' in actions:
            del actions['delete_selected']
        return actions


@admin.register(Position)
class PositionAdmin(ReadOnlyAdminMixin, SimpleHistoryAdmin):
    list_display = ('title', 'category', 'default_role_code', 'is_active', 'order')
    list_filter = ('category', 'is_active', 'default_role_code')
    search_fields = ('title',)


@admin.register(StaffCounter)
class StaffCounterAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('year', 'last_sequence')
    ordering = ('-year',)


@admin.register(StaffMember)
class StaffMemberAdmin(ReadOnlyAdminMixin, SimpleHistoryAdmin):
    list_display = ('staff_number', 'first_name', 'last_name', 'position', 'status', 'employment_type', 'hire_date', 'user', 'is_archived')
    list_filter = ('status', 'position__category', 'position', 'employment_type', 'is_archived')
    search_fields = ('staff_number', 'first_name', 'last_name', 'phone_number', 'email')


@admin.register(StaffStatusChange)
class StaffStatusChangeAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('staff', 'old_status', 'new_status', 'actor', 'timestamp')
    list_filter = ('old_status', 'new_status', 'timestamp')
    search_fields = ('staff__staff_number', 'staff__first_name', 'staff__last_name', 'reason')


@admin.register(ClassTeacherAssignment)
class ClassTeacherAssignmentAdmin(ReadOnlyAdminMixin, SimpleHistoryAdmin):
    list_display = ('section', 'staff', 'start_date', 'end_date', 'is_active', 'created_by')
    list_filter = ('is_active', 'section__academic_year', 'section__shift')
    search_fields = ('staff__first_name', 'staff__last_name', 'staff__staff_number', 'section__name')


@admin.register(SubjectTeacherAssignment)
class SubjectTeacherAssignmentAdmin(ReadOnlyAdminMixin, SimpleHistoryAdmin):
    list_display = ('section', 'subject', 'staff', 'start_date', 'end_date', 'is_active', 'created_by')
    list_filter = ('is_active', 'section__academic_year', 'section__shift', 'subject')
    search_fields = ('staff__first_name', 'staff__last_name', 'staff__staff_number', 'section__name', 'subject__name')
