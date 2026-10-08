from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin
from apps.students.models import (
    Student, Guardian, StudentGuardian, Enrollment, StudentStatusChange,
    StudentDocument, AdmissionCounter, PromotionRun, PromotionRunItem,
    PromotionDraft, PromotionDraftItem, CapacityOverrideRequest, StudentLifecycleEvent
)


@admin.register(AdmissionCounter)
class AdmissionCounterAdmin(admin.ModelAdmin):
    list_display = ('year', 'last_sequence')


@admin.register(Student)
class StudentAdmin(SimpleHistoryAdmin):
    list_display = ('admission_number', 'first_name', 'last_name', 'gender', 'date_of_birth', 'status', 'is_archived')
    list_filter = ('status', 'gender', 'is_archived')
    search_fields = ('admission_number', 'first_name', 'last_name')


@admin.register(Guardian)
class GuardianAdmin(SimpleHistoryAdmin):
    list_display = ('full_name', 'phone_number', 'email', 'occupation', 'user')
    search_fields = ('full_name', 'phone_number', 'email')


@admin.register(StudentGuardian)
class StudentGuardianAdmin(admin.ModelAdmin):
    list_display = ('student', 'guardian', 'relationship', 'is_primary_contact', 'is_emergency_contact')
    list_filter = ('relationship', 'is_primary_contact')


@admin.register(Enrollment)
class EnrollmentAdmin(SimpleHistoryAdmin):
    list_display = ('student', 'academic_year', 'section', 'status', 'start_date', 'end_date')
    list_filter = ('academic_year', 'status')
    search_fields = ('student__first_name', 'student__last_name', 'student__admission_number')


@admin.register(StudentStatusChange)
class StudentStatusChangeAdmin(admin.ModelAdmin):
    list_display = ('student', 'old_status', 'new_status', 'actor', 'timestamp')
    list_filter = ('old_status', 'new_status', 'timestamp')


@admin.register(StudentDocument)
class StudentDocumentAdmin(admin.ModelAdmin):
    list_display = ('student', 'document_type', 'original_filename', 'file_size', 'is_archived', 'uploaded_by', 'uploaded_at')
    list_filter = ('document_type', 'is_archived', 'uploaded_at')


@admin.register(CapacityOverrideRequest)
class CapacityOverrideRequestAdmin(admin.ModelAdmin):
    list_display = ('student', 'section', 'requested_by', 'status', 'decided_by', 'created_at')
    list_filter = ('status', 'academic_year', 'created_at')
    search_fields = ('student__first_name', 'student__last_name', 'requested_by__phone_number', 'reason')


class ReadOnlyAdminMixin:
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


@admin.register(PromotionRun)
class PromotionRunAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        'source_year', 'target_year', 'executed_by', 'executed_at',
        'status', 'is_rolled_back', 'promoted_count', 'repeated_count',
        'graduated_count', 'withdrawn_count'
    )
    list_filter = ('status', 'is_rolled_back', 'executed_at')
    search_fields = ('source_year__name', 'target_year__name', 'executed_by__phone_number')


@admin.register(PromotionRunItem)
class PromotionRunItemAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        'run', 'student', 'outcome', 'source_previous_status',
        'student_previous_status', 'student_new_status'
    )
    list_filter = ('outcome', 'student_new_status')
    search_fields = ('student__admission_number', 'student__first_name', 'student__last_name')


@admin.register(PromotionDraft)
class PromotionDraftAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('source_year', 'target_year', 'created_by', 'status', 'created_at')
    list_filter = ('status', 'source_year', 'target_year')
    search_fields = ('source_year__name', 'target_year__name', 'created_by__phone_number')


@admin.register(PromotionDraftItem)
class PromotionDraftItemAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('draft', 'student', 'outcome', 'target_section', 'is_manual_override', 'flag')
    list_filter = ('outcome', 'flag', 'is_manual_override')
    search_fields = ('student__admission_number', 'student__first_name', 'student__last_name')


@admin.register(StudentLifecycleEvent)
class StudentLifecycleEventAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('student', 'action_type', 'effective_date', 'old_status', 'new_status', 'actor', 'created_at')
    list_filter = ('action_type', 'effective_date', 'created_at')
    search_fields = ('student__admission_number', 'student__first_name', 'student__last_name', 'reason')
    date_hierarchy = 'effective_date'



