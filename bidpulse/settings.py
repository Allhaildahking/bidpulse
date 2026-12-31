import os
import secrets
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
DEBUG = os.environ.get("DJANGO_DEBUG", "false").lower() == "true"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = secrets.token_urlsafe(64)
    else:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is false.")
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "core.middleware.SecurityHeadersMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.middleware.PersistentAuthRateLimitMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "bidpulse.urls"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
WSGI_APPLICATION = "bidpulse.wsgi.application"
ASGI_APPLICATION = "bidpulse.asgi.application"

DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL and not DEBUG:
    raise ImproperlyConfigured("DATABASE_URL must be set outside local development; refusing to use ephemeral SQLite.")

DATABASES = {
    "default": dj_database_url.config(
        default=DATABASE_URL or f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=60,
        ssl_require=os.environ.get(
            "DATABASE_SSL_REQUIRE", "false" if DEBUG else "true"
        ).lower() == "true",
    )
}

AUTH_USER_MODEL = "core.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    # Hashed filenames need collectstatic, which local runs and tests do not do.
    "staticfiles": {"BACKEND": (
        "django.contrib.staticfiles.storage.StaticFilesStorage" if DEBUG
        else "whitenoise.storage.CompressedManifestStaticFilesStorage"
    )},
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Production sessions expire after 12 hours of inactivity and when the browser closes.
SESSION_COOKIE_AGE = 12 * 60 * 60
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SAMESITE = "Lax"

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_SSL_REDIRECT = not DEBUG
SECURE_HSTS_SECONDS = 31536000 if not DEBUG else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# Prefer Sendliberty when configured: it sends through connected Gmail without
# requiring a custom domain. Resend remains available as an alternative.
if os.environ.get("SL_API_KEY"):
    EMAIL_BACKEND = "core.email_backend.SendlibertyEmailBackend"
    DEFAULT_FROM_EMAIL = os.environ.get("SL_FROM", "")
elif os.environ.get("RESEND_API_KEY"):
    EMAIL_BACKEND = "core.email_backend.ResendEmailBackend"
    DEFAULT_FROM_EMAIL = os.environ.get("RESEND_FROM_EMAIL", "")
elif DEBUG:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
    DEFAULT_FROM_EMAIL = "Brassfern <noreply@localhost>"
else:
    EMAIL_BACKEND = "core.email_backend.ResendEmailBackend"
    DEFAULT_FROM_EMAIL = os.environ.get("RESEND_FROM_EMAIL", "")


# The app is deployed behind Render's reverse proxy. Only trust the rightmost
# forwarded address added by that proxy; never trust the leftmost client value.
BRASSFERN_TRUST_X_FORWARDED_FOR = os.environ.get(
    "BRASSFERN_TRUST_X_FORWARDED_FOR", "true"
).lower() == "true"

# Public address shown on the privacy and terms pages. Empty until there is one.
BRASSFERN_CONTACT_EMAIL = os.environ.get("BRASSFERN_CONTACT_EMAIL", "").strip()

# Fixed-window limits are shared by every web worker through PostgreSQL.
BRASSFERN_RATE_LIMITS = {
    "login": {"window_seconds": 15 * 60, "max_attempts": 8},
    "admin_login": {"window_seconds": 15 * 60, "max_attempts": 8},
    "feedback": {"window_seconds": 60 * 60, "max_attempts": 5},
    "signup": {"window_seconds": 60 * 60, "max_attempts": 5},
    "password_reset": {"window_seconds": 60 * 60, "max_attempts": 5},
    "password_reset_confirm": {"window_seconds": 15 * 60, "max_attempts": 10},
    "verify_email": {"window_seconds": 60 * 60, "max_attempts": 20},
    "resend_verification": {"window_seconds": 60 * 60, "max_attempts": 5},
    "account_delete": {"window_seconds": 15 * 60, "max_attempts": 5},
    "profile_create": {"window_seconds": 60 * 60, "max_attempts": 10},
    "profile_filter": {"window_seconds": 60 * 60, "max_attempts": 30},
}
