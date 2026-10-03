from django.contrib.auth.mixins import AccessMixin
from django.core.exceptions import PermissionDenied
from apps.accounts.permissions import user_has_any_role
from apps.accounts.services import record_auth_event
from apps.accounts.models import AuthEvent


class RoleRequiredMixin(AccessMixin):
    """CBV Mixin restricting access to users holding ANY of the specified allowed roles."""
    allowed_roles = []

    def get_allowed_roles(self):
        return self.allowed_roles

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        allowed_roles = self.get_allowed_roles()
        if not user_has_any_role(request.user, allowed_roles):
            record_auth_event(
                request=request,
                event_type=AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'allowed_roles': allowed_roles, 'path': request.path}
            )
            raise PermissionDenied("You do not have permission to access this resource.")

        return super().dispatch(request, *args, **kwargs)


class PermissionRequiredMixin(AccessMixin):
    """CBV Mixin restricting access to users holding the specified permission."""
    required_permission = None

    def get_required_permission(self):
        return self.required_permission

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        perm = self.get_required_permission()
        from apps.accounts.permissions import user_has_permission
        if not perm or not user_has_permission(request.user, perm):
            record_auth_event(
                request=request,
                event_type=AuthEvent.EVENT_PERMISSION_DENIED,
                user=request.user,
                details={'required_permission': perm, 'path': request.path}
            )
            raise PermissionDenied("You do not have permission to access this resource.")

        return super().dispatch(request, *args, **kwargs)
