import uuid
from django.db import models
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from simple_history.models import HistoricalRecords
from apps.core.models import BaseModel
from apps.accounts.permissions import RoleCode


class Role(BaseModel):
    """Role model representing permissions and responsibilities in the school system."""
    code = models.CharField(max_length=50, unique=True, choices=RoleCode.CHOICES, db_index=True)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, default='')

    history = HistoricalRecords()

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class UserManager(BaseUserManager):
    """Custom user manager supporting phone_number as primary identifier and optional email."""

    def create_user(self, phone_number, password=None, email=None, **extra_fields):
        if not phone_number:
            raise ValueError("Users must have a valid phone number.")

        if email:
            email = self.normalize_email(email)
        else:
            email = None

        user = self.model(
            phone_number=phone_number,
            email=email,
            **extra_fields
        )
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, phone_number, password=None, email=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('is_active', True)

        if extra_fields.get('is_staff') is not True:
            raise ValueError('Superuser must have is_staff=True.')
        if extra_fields.get('is_superuser') is not True:
            raise ValueError('Superuser must have is_superuser=True.')

        user = self.create_user(phone_number, password, email, **extra_fields)
        
        # Ensure superuser gets ADMIN role
        admin_role, _ = Role.objects.get_or_create(
            code=RoleCode.ADMIN,
            defaults={'name': 'System Administrator', 'description': 'Full system administrative control'}
        )
        user.roles.add(admin_role)
        return user


class User(AbstractBaseUser, PermissionsMixin, BaseModel):
    """Custom User model using phone_number as unique primary username and optional email."""
    phone_number = models.CharField(max_length=30, unique=True, db_index=True)
    email = models.EmailField(unique=True, null=True, blank=True, db_index=True)
    first_name = models.CharField(max_length=150)
    last_name = models.CharField(max_length=150)
    
    roles = models.ManyToManyField(Role, related_name='users', blank=True)
    must_change_password = models.BooleanField(
        default=False,
        help_text="Designates whether this user must change their password on first login."
    )

    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(auto_now_add=True)

    objects = UserManager()

    USERNAME_FIELD = 'phone_number'
    REQUIRED_FIELDS = ['first_name', 'last_name']

    history = HistoricalRecords()

    class Meta:
        ordering = ['first_name', 'last_name']
        verbose_name = 'User'
        verbose_name_plural = 'Users'

    def __str__(self):
        full_name = f"{self.first_name} {self.last_name}".strip()
        if self.email:
            return f"{full_name} ({self.phone_number} / {self.email})"
        return f"{full_name} ({self.phone_number})"

    @property
    def get_full_name(self):
        class CallableString(str):
            def __call__(self):
                return str(self)

        return CallableString(f"{self.first_name} {self.last_name}".strip())

    def has_role(self, role_code):
        """Check if user has a specific role code."""
        return self.roles.filter(code=role_code).exists()


class UserProfile(BaseModel):
    """User profile model containing supplementary information."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    address = models.TextField(blank=True, default='')
    emergency_contact = models.CharField(max_length=50, blank=True, default='')
    avatar = models.ImageField(upload_to='avatars/', null=True, blank=True)

    history = HistoricalRecords()

    def __str__(self):
        return f"Profile of {self.user.get_full_name}"


class AuthEvent(models.Model):
    """Security audit log model recording authentication and permission events."""
    
    EVENT_LOGIN_SUCCESS = 'LOGIN_SUCCESS'
    EVENT_LOGIN_FAILURE = 'LOGIN_FAILURE'
    EVENT_LOGOUT = 'LOGOUT'
    EVENT_PERMISSION_DENIED = 'PERMISSION_DENIED'
    EVENT_PASSWORD_CHANGE = 'PASSWORD_CHANGE'

    EVENT_TYPE_CHOICES = [
        (EVENT_LOGIN_SUCCESS, 'Login Success'),
        (EVENT_LOGIN_FAILURE, 'Login Failure'),
        (EVENT_LOGOUT, 'Logout'),
        (EVENT_PERMISSION_DENIED, 'Permission Denied'),
        (EVENT_PASSWORD_CHANGE, 'Password Change'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True, related_name='auth_events')
    username_or_phone_attempted = models.CharField(max_length=255, blank=True, default='')
    event_type = models.CharField(max_length=50, choices=EVENT_TYPE_CHOICES, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True, default='')
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['-timestamp']
        verbose_name = 'Auth Event'
        verbose_name_plural = 'Auth Events'

    def __str__(self):
        return f"[{self.timestamp.strftime('%Y-%m-%d %H:%M:%S')}] {self.event_type} - {self.username_or_phone_attempted or (self.user.phone_number if self.user else 'Unknown')}"


from django.db.models.signals import m2m_changed
from django.dispatch import receiver


@receiver(m2m_changed, sender=User.roles.through)
def invalidate_user_role_cache_on_m2m(sender, instance, action, **kwargs):
    """Automatically invalidate cached role codes whenever user roles change."""
    if action.startswith('post_'):
        if isinstance(instance, User) and hasattr(instance, '_cached_role_codes'):
            delattr(instance, '_cached_role_codes')
