import os
from pathlib import Path
from decouple import config

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Quick-start development settings - unsuitable for production
SECRET_KEY = config('SECRET_KEY', default='django-insecure-dev-secret-key-change-this-in-production-12345')

# Application definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    
    # Third party apps
    'axes',
    'simple_history',
    
    # Domain apps
    'apps.core.apps.CoreConfig',
    'apps.accounts.apps.AccountsConfig',
    'apps.academics.apps.AcademicsConfig',
    'apps.students.apps.StudentsConfig',
    'apps.staff.apps.StaffConfig',
    'apps.timetable.apps.TimetableConfig',
    'apps.attendance.apps.AttendanceConfig',
    'apps.grading.apps.GradingConfig',
]

# Phase 1 / Phase 2 Configuration Defaults
DEFAULT_SECTION_CAPACITY = 35
DEFAULT_PHONE_REGION = 'SO'
ADMISSION_NUMBER_FORMAT = "ADM-{year}-{seq:04d}"
STAFF_NUMBER_FORMAT = "STF-{year}-{seq:04d}"

# Attendance Configuration (Stage 3)
ATTENDANCE_TEACHER_EDIT_DAYS = config('ATTENDANCE_TEACHER_EDIT_DAYS', default=2, cast=int)
ATTENDANCE_CONSECUTIVE_ABSENCE_ALERT = config('ATTENDANCE_CONSECUTIVE_ABSENCE_ALERT', default=3, cast=int)
ATTENDANCE_LOW_RATE_PERCENT = config('ATTENDANCE_LOW_RATE_PERCENT', default=85, cast=int)

# Staff Attendance Configuration (Stage 4)
STAFF_ATTENDANCE_HEAD_TEACHER_EDIT_DAYS = config('STAFF_ATTENDANCE_HEAD_TEACHER_EDIT_DAYS', default=7, cast=int)
STAFF_ATTENDANCE_CONSECUTIVE_ABSENCE_ALERT = config('STAFF_ATTENDANCE_CONSECUTIVE_ABSENCE_ALERT', default=3, cast=int)
STAFF_ATTENDANCE_LOW_RATE_PERCENT = config('STAFF_ATTENDANCE_LOW_RATE_PERCENT', default=90, cast=int)
STAFF_ATTENDANCE_LATE_ALERT_COUNT = config('STAFF_ATTENDANCE_LATE_ALERT_COUNT', default=5, cast=int)

# Grading Configuration (Stage 9)
GRADING_CORRECTION_WINDOW_DAYS = config('GRADING_CORRECTION_WINDOW_DAYS', default=3, cast=int)

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'simple_history.middleware.HistoryRequestMiddleware',
    'axes.middleware.AxesMiddleware',
    'apps.core.middleware.SessionTimeoutMiddleware',
    'apps.accounts.middleware.MustChangePasswordMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'apps.core.context_processors.site_context',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# Database Configuration (PostgreSQL Only)
DB_NAME = config('POSTGRES_DB', default='')
DB_USER = config('POSTGRES_USER', default='')
DB_PASSWORD = config('POSTGRES_PASSWORD', default='')
DB_HOST = config('POSTGRES_HOST', default='localhost')
DB_PORT = config('POSTGRES_PORT', default='5432')

if not DB_NAME or not DB_USER:
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured("POSTGRES_DB and POSTGRES_USER environment variables must be configured.")

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': DB_NAME,
        'USER': DB_USER,
        'PASSWORD': DB_PASSWORD,
        'HOST': DB_HOST,
        'PORT': DB_PORT,
    }
}

# Custom User Model
AUTH_USER_MODEL = 'accounts.User'

# Authentication Backends
AUTHENTICATION_BACKENDS = [
    'axes.backends.AxesBackend',
    'apps.accounts.backends.EmailOrPhoneBackend',
    'django.contrib.auth.backends.ModelBackend',
]

# Axes Configuration
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = 0.25  # 15 minutes
AXES_LOCKOUT_TEMPLATE = 'accounts/lockout.html'
AXES_RESET_ON_SUCCESS = True

# Session settings
SESSION_COOKIE_AGE = 1800  # 30 minutes
SESSION_SAVE_EVERY_REQUEST = True
SESSION_TIMEOUT_SECONDS = 1800

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {'min_length': 8},
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Africa/Mogadishu'
USE_I18N = True
USE_TZ = True

# Static files (CSS, JavaScript, Images)
STATIC_URL = 'static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_URL = 'media/'
MEDIA_ROOT = BASE_DIR / 'media'

# Private Storage & Document Configuration
PRIVATE_MEDIA_ROOT = config('PRIVATE_MEDIA_ROOT', default=str(BASE_DIR / 'private_media'))
MAX_UPLOAD_SIZE_BYTES = config('MAX_UPLOAD_SIZE_BYTES', default=5 * 1024 * 1024, cast=int)  # 5 MB
MAX_STUDENT_DOCUMENTS = config('MAX_STUDENT_DOCUMENTS', default=20, cast=int)
MAX_IMAGE_PIXELS = config('MAX_IMAGE_PIXELS', default=60_000_000, cast=int)  # 60 MP
SCHOOL_NAME = config('SCHOOL_NAME', default='School Management System')


DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Login / Logout URLs
LOGIN_URL = 'accounts:login'
LOGIN_REDIRECT_URL = 'core:dashboard'
LOGOUT_REDIRECT_URL = 'accounts:login'

# Redis & Celery Config
REDIS_URL = config('REDIS_URL', default='redis://localhost:6379/0')
CELERY_BROKER_URL = config('CELERY_BROKER_URL', default='redis://localhost:6379/0')
CELERY_RESULT_BACKEND = REDIS_URL

# Grading Configuration (Stage 9 Step 4)
GRADING_CORRECTION_WINDOW_DAYS = config('GRADING_CORRECTION_WINDOW_DAYS', default=3, cast=int)
GRADING_OVERRIDE_SESSION_MINUTES = config('GRADING_OVERRIDE_SESSION_MINUTES', default=60, cast=int)
