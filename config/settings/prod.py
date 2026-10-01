from .base import *
from decouple import config
from django.core.exceptions import ImproperlyConfigured

DEBUG = False

# Must fail to start if SECRET_KEY or ALLOWED_HOSTS are missing
RAW_SECRET_KEY = config('SECRET_KEY', default='')
if not RAW_SECRET_KEY or RAW_SECRET_KEY.startswith('django-insecure'):
    raise ImproperlyConfigured("SECRET_KEY environment variable is missing or insecure for production!")

SECRET_KEY = RAW_SECRET_KEY

RAW_ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='')
if not RAW_ALLOWED_HOSTS:
    raise ImproperlyConfigured("ALLOWED_HOSTS environment variable is required in production!")

ALLOWED_HOSTS = [host.strip() for host in RAW_ALLOWED_HOSTS.split(',') if host.strip()]

# Database configuration for Production
DB_NAME = config('POSTGRES_DB', default='')
DB_USER = config('POSTGRES_USER', default='')
DB_PASSWORD = config('POSTGRES_PASSWORD', default='')
DB_HOST = config('POSTGRES_HOST', default='')
DB_PORT = config('POSTGRES_PORT', default='5432')

if not DB_NAME or not DB_USER:
    raise ImproperlyConfigured("POSTGRES_DB and POSTGRES_USER environment variables are required in production!")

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

# Production Security Headers
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
