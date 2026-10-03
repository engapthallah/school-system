from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from simple_history.admin import SimpleHistoryAdmin
from apps.accounts.models import User, Role, UserProfile, AuthEvent


@admin.register(Role)
class RoleAdmin(SimpleHistoryAdmin):
    list_display = ('code', 'name', 'description')
    search_fields = ('code', 'name')


@admin.register(User)
class UserAdmin(BaseUserAdmin, SimpleHistoryAdmin):
    list_display = ('phone_number', 'email', 'first_name', 'last_name', 'get_roles', 'must_change_password', 'is_staff', 'is_active')
    list_filter = ('roles', 'must_change_password', 'is_staff', 'is_active')
    search_fields = ('phone_number', 'email', 'first_name', 'last_name')
    ordering = ('first_name', 'last_name')
    
    fieldsets = (
        (None, {'fields': ('phone_number', 'password')}),
        ('Personal Info', {'fields': ('first_name', 'last_name', 'email')}),
        ('Permissions & Roles', {'fields': ('roles', 'must_change_password', 'is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions')}),
        ('Important dates', {'fields': ('last_login', 'date_joined')}),
    )

    def get_roles(self, obj):
        return ", ".join([role.name for role in obj.roles.all()])
    get_roles.short_description = 'Roles'

    def has_delete_permission(self, request, obj=None):
        return False

    def get_actions(self, request):
        if request is None:
            return {}
        actions = super().get_actions(request)
        if 'delete_selected' in actions:
            del actions['delete_selected']
        return actions



@admin.register(UserProfile)
class UserProfileAdmin(SimpleHistoryAdmin):
    list_display = ('user', 'address', 'emergency_contact')
    search_fields = ('user__first_name', 'user__last_name', 'user__phone_number')


@admin.register(AuthEvent)
class AuthEventAdmin(admin.ModelAdmin):
    list_display = ('timestamp', 'event_type', 'user', 'username_or_phone_attempted', 'ip_address')
    list_filter = ('event_type', 'timestamp')
    search_fields = ('user__phone_number', 'user__email', 'username_or_phone_attempted', 'ip_address')
    readonly_fields = ('id', 'user', 'username_or_phone_attempted', 'event_type', 'ip_address', 'user_agent', 'timestamp', 'details')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

