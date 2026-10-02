import time
from django.conf import settings
from django.contrib.auth import logout
from django.contrib import messages
from django.shortcuts import redirect


class SessionTimeoutMiddleware:
    """Middleware enforcing session expiration after inactivity."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            last_activity = request.session.get('last_activity')
            now = int(time.time())
            timeout = getattr(settings, 'SESSION_TIMEOUT_SECONDS', 1800)

            if last_activity and (now - last_activity > timeout):
                logout(request)
                request.session.flush()
                messages.warning(request, "Your session has expired due to inactivity. Please log in again.")
                return redirect('accounts:login')

            # Throttle session update so it writes to database at most once per 60 seconds
            if not last_activity or (now - last_activity >= 60):
                request.session['last_activity'] = now


        response = self.get_response(request)
        return response
