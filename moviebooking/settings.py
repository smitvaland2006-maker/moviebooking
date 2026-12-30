import os
from pathlib import Path

import dj_database_url # type: ignore
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env", override=True)

# True when running on Vercel (Vercel sets this variable itself)
ON_VERCEL = bool(os.getenv("VERCEL"))


def env_bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------- secrets / basics
RAZORPAY_KEY_ID = os.getenv("RAZORPAY_KEY_ID", "")
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "")
RAZORPAY_WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")

# The real key lives in .env (local) or in Vercel's Environment Variables (live).
# The fallback below is only for a quick local start and is not used on the live site.
SECRET_KEY = os.getenv("SECRET_KEY") or "local-dev-only-not-a-real-secret-key"
if ON_VERCEL and SECRET_KEY.startswith("local-dev-only"):
    raise RuntimeError("Set SECRET_KEY in the Vercel Environment Variables.")

DEBUG = env_bool("DEBUG", default=not ON_VERCEL)

ALLOWED_HOSTS = ["localhost", "127.0.0.1", ".ngrok-free.app", ".ngrok-free.dev", ".ngrok.io", ".vercel.app"]
ALLOWED_HOSTS += [h.strip() for h in os.getenv("ALLOWED_HOSTS", "").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = ["https://*.vercel.app", "https://*.ngrok-free.app", "https://*.ngrok-free.dev"]
CSRF_TRUSTED_ORIGINS += [o.strip() for o in os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]

if ON_VERCEL:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True


# ---------------------------------------------------------------- apps
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'movies',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'moviebooking.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'moviebooking.wsgi.application'


# ---------------------------------------------------------------- database
# Live site / any machine with DATABASE_URL set  -> PostgreSQL
# Your laptop without DATABASE_URL               -> SQLite (db.sqlite3)
if os.getenv("DATABASE_URL"):
    DATABASES = {
        "default": dj_database_url.config(conn_max_age=0, ssl_require=not env_bool("DB_NO_SSL")),
    }
    # works with Neon / pgbouncer style pooled connections
    DATABASES["default"]["DISABLE_SERVER_SIDE_CURSORS"] = True
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
            'OPTIONS': {
                "timeout": 30,
                "transaction_mode": "IMMEDIATE",
                "init_command": "PRAGMA journal_mode=WAL;",
            },
        }
    }


AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True


# ---------------------------------------------------------------- static + media files
STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'      # Vercel runs collectstatic into this folder

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# On Vercel the disk is not kept between requests, so uploaded images (posters) are stored
# inside the database instead. On your laptop they stay in the media/ folder as before.
USE_DB_MEDIA = env_bool("USE_DB_MEDIA", default=ON_VERCEL)

STORAGES = {
    "default": {
        "BACKEND": "movies.db_storage.DatabaseStorage" if USE_DB_MEDIA
        else "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'movie_list'
LOGOUT_REDIRECT_URL = 'movie_list'


# ---------------------------------------------------------------- Celery (background jobs)
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
# Fail fast if Redis is down, so a booking never waits for the queue
CELERY_BROKER_TRANSPORT_OPTIONS = {
    "max_retries": 1, "interval_start": 0, "interval_step": 0.1,
    "interval_max": 0.2, "socket_connect_timeout": 1,
}
# Vercel cannot run a Celery worker, so the live demo runs the same task directly
# (set CELERY_EAGER=1 there). On your laptop leave it unset and run the real worker.
CELERY_TASK_ALWAYS_EAGER = env_bool("CELERY_EAGER", default=False)
CELERY_TASK_EAGER_PROPAGATES = False


# ---------------------------------------------------------------- email
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
if EMAIL_HOST_USER and EMAIL_HOST_PASSWORD:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = "smtp.gmail.com"
    EMAIL_PORT = 587
    EMAIL_USE_TLS = True
    EMAIL_TIMEOUT = 10
elif ON_VERCEL:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"   # shows in the Vercel logs
else:
    # no credentials: emails are saved as files in the sent_emails folder
    EMAIL_BACKEND = "django.core.mail.backends.filebased.EmailBackend"
    EMAIL_FILE_PATH = str(BASE_DIR / "sent_emails")
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", EMAIL_HOST_USER or "tickets@moviebooking.local")