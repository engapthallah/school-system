from apps.core.models import AuditEvent
from apps.accounts.services import get_client_ip


def record_audit_event(request=None, event_type="", actor=None, object_type="", object_id="", metadata=None):
    """Record a general domain audit event into AuditEvent model. Append-only."""
    ip_address = get_client_ip(request) if request else None
    if not actor and request and hasattr(request, 'user') and request.user.is_authenticated:
        actor = request.user

    return AuditEvent.objects.create(
        event_type=event_type,
        actor=actor if actor and actor.is_authenticated else None,
        ip_address=ip_address,
        object_type=object_type,
        object_id=str(object_id) if object_id else '',
        metadata=metadata or {}
    )
