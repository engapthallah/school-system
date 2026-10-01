import os
import socket
from .base import *
from decouple import config

DEBUG = True

ALLOWED_HOSTS = [host.strip() for host in config('ALLOWED_HOSTS', default='localhost,127.0.0.1,0.0.0.0').split(',') if host.strip()]

