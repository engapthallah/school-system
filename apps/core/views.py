from django.views.generic import TemplateView
from django.contrib.auth.mixins import LoginRequiredMixin
from apps.accounts.models import AuthEvent


class DashboardView(LoginRequiredMixin, TemplateView):
    template_name = 'core/dashboard.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        context['user_roles'] = user.roles.all()
        context['recent_auth_events'] = AuthEvent.objects.filter(user=user)[:5] if user.is_authenticated else []
        return context
