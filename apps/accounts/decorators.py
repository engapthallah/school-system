from functools import wraps
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from apps.accounts.permissions import user_has_any_role
from apps.accounts.services import record_auth_event
from apps.accounts.models import AuthEvent


def role_required(*allowed_roles):
    """FBV decorator enforcing user possesses ANY of the specified allowed roles."""
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect('accounts:login')

            if not user_has_any_role(request.user, allowed_roles):
                record_auth_event(
                    request=request,
                    event_type=AuthEvent.EVENT_PERMISSION_DENIED,
                    user=request.user,
                    details={'allowed_roles': list(allowed_roles), 'path': request.path}
                )
                raise PermissionDenied("You do not have permission to access this resource.")

            return view_func(request, *args, **kwargs)
        return _wrapped_view
    return decorator


def permission_required(permission_name):
    """FBV decorator enforcing user possesses the specified permission."""
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect('accounts:login')

            from apps.accounts.permissions import user_has_permission
            if not user_has_permission(request.user, permission_name):
                record_auth_event(
                    request=request,
                    event_type=AuthEvent.EVENT_PERMISSION_DENIED,
                    user=request.user,
                    details={'required_permission': permission_name, 'path': request.path}
                )
                raise PermissionDenied("You do not have permission to access this resource.")

            return view_func(request, *args, **kwargs)
        return _wrapped_view
    return decorator
