from django.shortcuts import redirect
from django.urls import reverse


class MustChangePasswordMiddleware:
    """Middleware enforcing password change for users flagged with must_change_password=True."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and getattr(request.user, 'must_change_password', False):
            allowed_paths = [
                reverse('accounts:force_password_change'),
                reverse('accounts:logout'),
            ]
            current_path = request.path

            # Allow static & media files
            if not any(current_path.startswith(prefix) for prefix in ['/static/', '/media/']):
                if current_path not in allowed_paths:
                    return redirect('accounts:force_password_change')

        response = self.get_response(request)
        return response
