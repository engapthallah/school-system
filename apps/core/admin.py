from django.contrib import admin
from apps.core.models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ['timestamp', 'event_type', 'actor', 'object_type', 'object_id', 'ip_address']
    list_filter = ['event_type', 'object_type', 'timestamp']
    search_fields = ['event_type', 'object_type', 'object_id', 'actor__phone_number', 'actor__first_name', 'actor__last_name']
    readonly_fields = ['id', 'event_type', 'actor', 'ip_address', 'object_type', 'object_id', 'metadata', 'timestamp']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
