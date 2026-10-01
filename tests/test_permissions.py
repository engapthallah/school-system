import pytest
from apps.accounts.permissions import user_has_any_role, RoleCode
from apps.accounts.models import AuthEvent
from apps.accounts.decorators import role_required
from django.test import RequestFactory
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse


def test_user_has_any_role_single_role(teacher_user):
    """Test user_has_any_role with single role match."""
    assert user_has_any_role(teacher_user, [RoleCode.TEACHER]) is True
    assert user_has_any_role(teacher_user, [RoleCode.PARENT]) is False
    assert user_has_any_role(teacher_user, [RoleCode.TEACHER, RoleCode.PARENT]) is True


def test_user_has_any_role_multi_role(multi_role_user):
    """Test user_has_any_role with user possessing multiple roles."""
    assert user_has_any_role(multi_role_user, [RoleCode.TEACHER]) is True
    assert user_has_any_role(multi_role_user, [RoleCode.PARENT]) is True
    assert user_has_any_role(multi_role_user, [RoleCode.ACCOUNTANT]) is False
    assert user_has_any_role(multi_role_user, [RoleCode.ACCOUNTANT, RoleCode.PARENT]) is True


def test_superuser_bypasses_role_restriction(admin_user):
    """Test superuser bypasses all role constraints."""
    assert user_has_any_role(admin_user, [RoleCode.TEACHER]) is True
    assert user_has_any_role(admin_user, [RoleCode.PARENT]) is True


def test_role_required_decorator_access(rf, teacher_user, parent_user):
    """Test @role_required decorator permits allowed role and raises PermissionDenied for unauthorized role."""
    
    @role_required(RoleCode.TEACHER, RoleCode.HEAD_TEACHER)
    def dummy_view(request):
        return HttpResponse("Allowed")

    # Teacher access (Allowed)
    req_teacher = rf.get('/test/')
    req_teacher.user = teacher_user
    res = dummy_view(req_teacher)
    assert res.status_code == 200

    # Parent access (Denied)
    req_parent = rf.get('/test/')
    req_parent.user = parent_user
    with pytest.raises(PermissionDenied):
        dummy_view(req_parent)

    # Check PERMISSION_DENIED recorded in AuthEvent
    event = AuthEvent.objects.filter(user=parent_user, event_type=AuthEvent.EVENT_PERMISSION_DENIED).first()
    assert event is not None
