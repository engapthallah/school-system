from django import template
from apps.accounts.permissions import user_has_any_role, user_has_permission

register = template.Library()


@register.filter(name='has_role')
def has_role(user, allowed_roles_str):
    """Template filter checking if user has any of the comma-separated role codes."""
    if not allowed_roles_str:
        return False
    allowed_roles = [r.strip() for r in allowed_roles_str.split(',') if r.strip()]
    return user_has_any_role(user, allowed_roles)


@register.filter(name='has_perm')
def has_perm(user, perm_name):
    """Template filter checking if user has specific system permission."""
    return user_has_permission(user, perm_name)
