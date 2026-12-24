from pathlib import Path
import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env(DEBUG=(bool, False))
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY")
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=[])

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # third party
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "django_filters",
    "django_celery_beat",
    "django_celery_results",
    # local
    "apps.accounts",
    "apps.subscribers",
    "apps.campaigns",
    "apps.analytics",
    "apps.forms",
    "apps.automations",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "mailerup.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "mailerup.wsgi.application"
ASGI_APPLICATION = "mailerup.asgi.application"

DATABASES = {
    "default": env.db("DATABASE_URL", default="sqlite:///db.sqlite3")
}

AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "es-es"
TIME_ZONE = "Europe/Madrid"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_ROOT = BASE_DIR / "media"
STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# DRF
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "apps.accounts.authentication.CookieJWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    # JSON solo con charset UTF-8 (o ausente): DRF 3.17.1 decodificaba el cuerpo
    # con el códec que nombrara el cliente (charset=bz2_codec = bomba de
    # descompresión, CWE-409). DRF >=3.18.2 ya lo corrige (pin en requirements)
    # y este parser es defensa en profundidad. Se conservan form/multipart para
    # las subidas (recursos, CSV).
    "DEFAULT_PARSER_CLASSES": [
        "mailerup.parsers.SafeJSONParser",
        "rest_framework.parsers.FormParser",
        "rest_framework.parsers.MultiPartParser",
    ],
    "DEFAULT_FILTER_BACKENDS": ["django_filters.rest_framework.DjangoFilterBackend"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 25,
    # Throttling por ámbito: solo afecta a las vistas que declaran `throttle_scope`
    # (login y alta pública). No limita el resto de la API autenticada, donde hay
    # operaciones masivas legítimas (import/export de suscriptores, etc.).
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.ScopedRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {
        "login": "10/min",            # frena fuerza bruta / credential stuffing
        "subscribe": "30/min",        # frena abuso del formulario público de alta
        "track": "180/min",           # beacon de visitas de la web (no debe competir con el alta)
        "api_subscribe": "60/min",    # alta vía API key externa, por key
        "api_subscribe_ip": "120/min",  # tope por IP (pre-auth) del endpoint por-key
        "purchase_webhook": "120/min",  # webhook externo de compra (secreto compartido)
    },
    # Nº de proxies de confianza delante de Django para el identificador del
    # throttle. DRF usa el tramo N-ésimo contando desde el final de
    # X-Forwarded-For. Sin esto, DRF usa la cabecera tal cual: como nginx
    # reenvía X-Forwarded-For con $proxy_add_x_forwarded_for (que AÑADE la IP
    # de su conexión TCP al final en vez de sustituirla), un atacante podía
    # anteponer un valor propio y cambiarlo en cada petición para generar una
    # clave de throttle distinta y saltarse el límite de "login" (10/min).
    # Con NUM_PROXIES=1 se usa solo el último tramo, el que nginx añadió a
    # partir de la conexión TCP real (no falsificable).
    # Detrás de Cloudflare (topología de deploy/README.md) ese "último tramo"
    # sería la IP de SALIDA de Cloudflare, compartida por muchos visitantes: el
    # vhost embarcado lo resuelve con set_real_ip_from + real_ip_header
    # CF-Connecting-IP, que restaura al visitante y mantiene correcto este 1.
    # Si añades saltos de proxy de confianza, cuenta TODOS (Cloudflare
    # incluido) y sube este valor: con el último salto no confiable, un cliente
    # que llegue directo al origen puede forjar X-Forwarded-For y elegir su
    # clave de throttle. Ver deploy/README.md y backend/.env.example.
    "NUM_PROXIES": env.int("NUM_PROXIES", default=1),
}

# JWT
from datetime import timedelta
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
}

# Security headers
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_BROWSER_XSS_FILTER = True
X_FRAME_OPTIONS = 'DENY'
REFERRER_POLICY = 'strict-origin-when-cross-origin'

# Celery
CELERY_BROKER_URL = env("REDIS_URL", default="redis://localhost:6379/0")
CELERY_RESULT_BACKEND = "django-db"
CELERY_CACHE_BACKEND = "django-cache"
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TIMEZONE = "Europe/Madrid"

# URL pública para enlaces que se incrustan en los emails (baja, tracking, etc.)
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", default="http://localhost:8000")

# --- Envío progresivo de campañas -------------------------------------------
# El scheduler in-process envía como mucho CAMPAIGN_SEND_BATCH_SIZE correos cada
# CAMPAIGN_SEND_INTERVAL_SECONDS segundos, repartiendo listas grandes en el
# tiempo para no saturar al proveedor SMTP/API ni provocar bloqueos.
# Por defecto conservador: 5 correos / 60s = 300/hora. El SMTP de hosting
# compartido (Raiola, IONOS, Gmail…) suele tener límites bajos; mantenlo lento.
# Súbelo solo si tu proveedor permite más volumen por hora.
CAMPAIGN_SEND_BATCH_SIZE = env.int("CAMPAIGN_SEND_BATCH_SIZE", default=5)
CAMPAIGN_SEND_INTERVAL_SECONDS = env.int("CAMPAIGN_SEND_INTERVAL_SECONDS", default=60)
# Pon a "1" en los procesos web para que NO arranquen el scheduler (útil al
# escalar a varios workers: deja un único proceso dedicado al scheduler).
DISABLE_SCHEDULER = env.bool("MAILERUP_DISABLE_SCHEDULER", default=False)

# Maildir local donde caen los NDR (rebotes) del buzón BOUNCE_EMAIL — el
# scheduler lo lee periódicamente para registrar EmailBounce y marcar
# suscriptores en rebote duro. Vacío = ingesta de rebotes desactivada (no
# todos los despliegues tienen un buzón de rebotes local en el mismo host).
BOUNCE_MAILDIR_PATH = env("BOUNCE_MAILDIR_PATH", default="")

# Webhook genérico de compra (POST /api/webhooks/purchase/, cabecera
# X-Webhook-Secret): marca lifecycle_stage=cliente en los suscriptores con ese
# email. Vacío = endpoint desactivado (404) — genera uno con `openssl rand
# -hex 32` y configúralo aquí y en quien lo llame (Stripe, Zapier, n8n...).
PURCHASE_WEBHOOK_SECRET = env("PURCHASE_WEBHOOK_SECRET", default="")

# Scoring automático de awareness_level a partir de aperturas/clics (ver
# apps/subscribers/scoring.py), ejecutado dentro del mismo scheduler que
# envía campañas y procesa automatizaciones/rebotes.
SCORING_INTERVAL_SECONDS = env.int("SCORING_INTERVAL_SECONDS", default=300)

# El envío es siempre por SMTP (credenciales SMTP_* en backend/.env).
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="noreply@mailerup.com")
DEFAULT_FROM_NAME = env("DEFAULT_FROM_NAME", default="MailerUp")

# CORS
CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=["http://localhost:5173"])

# CSRF trusted origins (needed for the Django admin login behind HTTPS/proxy).
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])

# Spectacular (OpenAPI)
SPECTACULAR_SETTINGS = {
    "TITLE": "MailerUp API",
    "DESCRIPTION": "Email marketing platform API",
    "VERSION": "1.3.0",
}
