from django.contrib import admin
from .models import TeachingDay, Period, SubjectWeeklyLoad, TimetableEntry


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


@admin.register(TeachingDay)
class TeachingDayAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('weekday', 'name', 'is_teaching', 'order', 'created_at')
    list_filter = ('is_teaching',)
    ordering = ('order', 'weekday')


@admin.register(Period)
class PeriodAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'shift', 'order', 'start_time', 'end_time', 'kind', 'is_active')
    list_filter = ('shift', 'kind', 'is_active')
    ordering = ('shift__order', 'order')


@admin.register(SubjectWeeklyLoad)
class SubjectWeeklyLoadAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('grade_level', 'subject', 'periods_per_week', 'is_active')
    list_filter = ('grade_level', 'is_active')
    ordering = ('grade_level__order', 'subject__name')


@admin.register(TimetableEntry)
class TimetableEntryAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('section', 'weekday', 'period', 'subject', 'staff', 'academic_year', 'is_active', 'created_at')
    list_filter = ('academic_year', 'weekday', 'is_active', 'subject')
    search_fields = ('section__name', 'staff__first_name', 'staff__last_name', 'subject__name')
    ordering = ('academic_year', 'weekday', 'start_time')
