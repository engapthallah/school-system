from django.contrib.auth.backends import ModelBackend
from django.db.models import Q
from apps.accounts.models import User


class EmailOrPhoneBackend(ModelBackend):
    """Custom authentication backend allowing users to log in with either email or phone number."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if not username or not password:
            return None

        try:
            # Query by exact phone number OR case-insensitive email
            user = User.objects.filter(
                Q(phone_number__exact=username) | Q(email__iexact=username)
            ).distinct().first()
        except User.DoesNotExist:
            return None

        if user and user.check_password(password) and self.user_can_authenticate(user):
            return user

        return None
