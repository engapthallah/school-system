import os
import socket
from .base import *
from decouple import config

DEBUG = True

ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='localhost,127.0.0.1,0.0.0.0').split(',')

# Database selection: Use PostgreSQL if DB_NAME is set AND DB_HOST is resolvable, else SQLite
DB_NAME = config('POSTGRES_DB', default='')
DB_USER = config('POSTGRES_USER', default='')
DB_PASSWORD = config('POSTGRES_PASSWORD', default='')
DB_HOST = config('POSTGRES_HOST', default='localhost')
DB_PORT = config('POSTGRES_PORT', default='5432')

def is_host_resolvable(host):
    if not host or host == 'localhost' or host == '127.0.0.1':
        return True
    try:
        socket.gethostbyname(host)
        return True
    except socket.gaierror:
        return False

if DB_NAME and DB_USER and is_host_resolvable(DB_HOST):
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
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }
