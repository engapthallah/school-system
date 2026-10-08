from django.db import transaction
from apps.accounts.models import User, Role, UserProfile, AuthEvent


def get_client_ip(request):
    """Extract client IP address from HTTP request headers."""
    if not request:
        return None
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        ip = x_forwarded_for.split(',')[0].strip()
    else:
        ip = request.META.get('REMOTE_ADDR')
    return ip


def record_auth_event(request, event_type, user=None, username_attempted='', details=None):
    """Record a security audit log event into AuthEvent model."""
    ip_address = get_client_ip(request)
    user_agent = request.META.get('HTTP_USER_AGENT', '') if request else ''
    
    return AuthEvent.objects.create(
        user=user if user and user.is_authenticated else None,
        username_or_phone_attempted=username_attempted or (getattr(user, 'phone_number', '') if (user and user.is_authenticated) else ''),
        event_type=event_type,
        ip_address=ip_address,
        user_agent=user_agent,
        details=details or {}
    )


@transaction.atomic
def create_user_account(phone_number, password, first_name, last_name, email=None, role_codes=None, must_change_password=True, is_staff=False):
    """Business service to create a user account with assigned roles and profile."""
    user = User.objects.create_user(
        phone_number=phone_number,
        email=email,
        password=password,
        first_name=first_name,
        last_name=last_name,
        must_change_password=must_change_password,
        is_staff=is_staff
    )

    if role_codes:
        if isinstance(role_codes, str):
            role_codes = [role_codes]
        roles = Role.objects.filter(code__in=role_codes)
        user.roles.set(roles)

    # Automatically create user profile
    UserProfile.objects.create(user=user)

    return user


@transaction.atomic
def change_user_password(user, new_password, request=None):
    """Business service to update user password and clear must_change_password flag."""
    user.set_password(new_password)
    user.must_change_password = False
    user.save(update_fields=['password', 'must_change_password'])

    record_auth_event(
        request=request,
        event_type=AuthEvent.EVENT_PASSWORD_CHANGE,
        user=user,
        details={'action': 'password_changed'}
    )
    return user


@transaction.atomic
def update_user_profile(user, profile_data):
    """Business service to update user profile information."""
    profile, _ = UserProfile.objects.get_or_create(user=user)
    for field, value in profile_data.items():
        if hasattr(profile, field):
            setattr(profile, field, value)
    profile.save()
    return profile


@transaction.atomic
def deactivate_user(user, actor=None, reason='', request=None):
    """Business service to deactivate a user account without deleting audit records."""
    user.is_active = False
    user.save(update_fields=['is_active'])

    from apps.core.services import record_audit_event
    record_audit_event(
        request=request,
        event_type='USER_DEACTIVATED',
        actor=actor,
        object_type='User',
        object_id=str(user.id),
        metadata={'reason': reason, 'phone_number': user.phone_number}
    )
    return user

