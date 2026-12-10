import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "unsafe-development-key")
DEBUG = os.getenv("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = ["*"]
_line_public_domain = os.getenv("NGROK_DOMAIN", "").strip().removeprefix("https://").rstrip("/")
CSRF_TRUSTED_ORIGINS = [f"https://{_line_public_domain}"] if _line_public_domain else []


INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "incidents",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"
DATABASES = {"default": {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": os.getenv("POSTGRES_DB", "citizen_agent"),
    "USER": os.getenv("POSTGRES_USER", "citizen"),
    "PASSWORD": os.getenv("POSTGRES_PASSWORD", "change-me"),
    "HOST": os.getenv("POSTGRES_HOST", "postgres"),
    "PORT": os.getenv("POSTGRES_PORT", "5432"),
}}
LANGUAGE_CODE = "th"
TIME_ZONE = "Asia/Bangkok"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

RESOURCE_V2_OPTIMIZER_ENABLED = os.getenv("RESOURCE_V2_OPTIMIZER_ENABLED", "0") == "1"
RESOURCE_V2_OSRM_URL = os.getenv("RESOURCE_V2_OSRM_URL", "")
RESOURCE_PROVINCE_AI_CASE_LIMIT = 100
RESOURCE_V2_WAREHOUSE_BY_RESOURCE = json.loads(os.getenv("RESOURCE_V2_WAREHOUSE_BY_RESOURCE", "{}"))
RESOURCE_V2_CARGO_WEIGHTS = json.loads(os.getenv("RESOURCE_V2_CARGO_WEIGHTS", "[]"))
RESOURCE_V2_CARGO_VEHICLES = json.loads(os.getenv("RESOURCE_V2_CARGO_VEHICLES", "[]"))
