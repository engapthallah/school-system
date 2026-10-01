from django.contrib import messages
from django.contrib.auth import login, logout, authenticate
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import render, redirect
from django.views import View
from django.views.generic import TemplateView

from apps.accounts.models import AuthEvent
from apps.accounts.services import record_auth_event, change_user_password, update_user_profile


class CustomLoginView(View):
    template_name = 'accounts/login.html'

    def get(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect('core:dashboard')
        return render(request, self.template_name)

    def post(self, request, *args, **kwargs):
        username_or_phone = request.POST.get('username', '').strip()
        password = request.POST.get('password', '').strip()

        if not username_or_phone or not password:
            messages.error(request, "Please enter your phone number or email and password.")
            return render(request, self.template_name, {'username': username_or_phone})

        user = authenticate(request, username=username_or_phone, password=password)

        if user is not None:
            login(request, user)
            record_auth_event(
                request=request,
                event_type=AuthEvent.EVENT_LOGIN_SUCCESS,
                user=user,
                username_attempted=username_or_phone
            )

            if user.must_change_password:
                messages.warning(request, "For security reasons, you must set a new password before continuing.")
                return redirect('accounts:force_password_change')

            messages.success(request, f"Welcome back, {user.first_name}!")
            next_url = request.GET.get('next') or 'core:dashboard'
            return redirect(next_url)
        else:
            record_auth_event(
                request=request,
                event_type=AuthEvent.EVENT_LOGIN_FAILURE,
                user=None,
                username_attempted=username_or_phone,
                details={'reason': 'Invalid credentials'}
            )
            messages.error(request, "Invalid login credentials. Please try again.")
            return render(request, self.template_name, {'username': username_or_phone})


class CustomLogoutView(View):
    def get(self, request, *args, **kwargs):
        return self.post(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            record_auth_event(
                request=request,
                event_type=AuthEvent.EVENT_LOGOUT,
                user=request.user
            )
            logout(request)
            messages.info(request, "You have been logged out successfully.")
        return redirect('accounts:login')


class ForcePasswordChangeView(LoginRequiredMixin, View):
    template_name = 'accounts/force_password_change.html'

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name)

    def post(self, request, *args, **kwargs):
        password = request.POST.get('password', '').strip()
        password_confirm = request.POST.get('password_confirm', '').strip()

        if len(password) < 8:
            messages.error(request, "Password must be at least 8 characters long.")
            return render(request, self.template_name)

        if password != password_confirm:
            messages.error(request, "Passwords do not match.")
            return render(request, self.template_name)

        change_user_password(request.user, password, request)
        messages.success(request, "Your password has been updated successfully!")
        return redirect('core:dashboard')


class ProfileView(LoginRequiredMixin, TemplateView):
    template_name = 'accounts/profile.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        context['user'] = user
        context['roles'] = user.roles.all()
        context['recent_events'] = AuthEvent.objects.filter(user=user)[:10]
        return context

    def post(self, request, *args, **kwargs):
        address = request.POST.get('address', '').strip()
        emergency_contact = request.POST.get('emergency_contact', '').strip()

        update_user_profile(request.user, {
            'address': address,
            'emergency_contact': emergency_contact
        })
        messages.success(request, "Profile updated successfully.")
        return redirect('accounts:profile')
