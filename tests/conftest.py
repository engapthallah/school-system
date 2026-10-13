import pytest
from django.db import connection
from django.contrib.auth import get_user_model
from apps.accounts.models import Role, UserProfile
from apps.accounts.permissions import RoleCode

User = get_user_model()


@pytest.fixture(scope="session", autouse=True)
def guard_postgresql_only(django_db_setup, django_db_blocker):
    """Abort test session immediately if database vendor is not PostgreSQL."""
    with django_db_blocker.unblock():
        if connection.vendor != "postgresql":
            pytest.exit(f"Test session aborted: Database vendor must be PostgreSQL (found {connection.vendor})", returncode=1)


@pytest.fixture(scope="session", autouse=True)
def fast_hasher_for_tests():
    """Use fast password hasher during tests only to avoid CPU-bound PBKDF2 bottlenecks."""
    from django.conf import settings
    settings.PASSWORD_HASHERS = [
        'django.contrib.auth.hashers.MD5PasswordHasher',
    ]


@pytest.fixture(autouse=True)
def enable_db_access_for_all_tests(db):
    """Enable database access for all pytest cases."""
    pass


@pytest.fixture
def create_roles(db):
    """Fixture initializing base system roles."""
    roles = {}
    for code, name in RoleCode.CHOICES:
        role, _ = Role.objects.get_or_create(code=code, defaults={'name': name, 'description': f'{name} role'})
        roles[code] = role
    return roles


@pytest.fixture
def admin_user(create_roles):
    """Fixture for System Administrator user."""
    user = User.objects.create_user(
        phone_number='+252615999001',
        email='admin@test.com',
        password='Password123!',
        first_name='Admin',
        last_name='User',
        is_staff=True,
        is_superuser=True
    )
    user.roles.add(create_roles[RoleCode.ADMIN])
    UserProfile.objects.create(user=user)
    return user


@pytest.fixture
def teacher_user(create_roles):
    """Fixture for single-role Teacher user."""
    user = User.objects.create_user(
        phone_number='+252615999002',
        email='teacher@test.com',
        password='Password123!',
        first_name='Tariq',
        last_name='Teacher',
        must_change_password=False
    )
    user.roles.add(create_roles[RoleCode.TEACHER])
    UserProfile.objects.create(user=user)
    return user


@pytest.fixture
def parent_user(create_roles):
    """Fixture for single-role Parent user."""
    user = User.objects.create_user(
        phone_number='+252615999003',
        email='parent@test.com',
        password='Password123!',
        first_name='Fatima',
        last_name='Parent',
        must_change_password=False
    )
    user.roles.add(create_roles[RoleCode.PARENT])
    UserProfile.objects.create(user=user)
    return user


@pytest.fixture
def multi_role_user(create_roles):
    """Fixture for multi-role user (Teacher AND Parent)."""
    user = User.objects.create_user(
        phone_number='+252615999004',
        email='dual@test.com',
        password='Password123!',
        first_name='Omar',
        last_name='DualRole',
        must_change_password=False
    )
    user.roles.add(create_roles[RoleCode.TEACHER], create_roles[RoleCode.PARENT])
    UserProfile.objects.create(user=user)
    return user


@pytest.fixture
def must_change_password_user(create_roles):
    """Fixture for newly created staff user who must change password."""
    user = User.objects.create_user(
        phone_number='+252615999005',
        email='newstaff@test.com',
        password='TemporaryPass123!',
        first_name='New',
        last_name='Staff',
        must_change_password=True
    )
    user.roles.add(create_roles[RoleCode.REGISTRAR])
    UserProfile.objects.create(user=user)
    return user
