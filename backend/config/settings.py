import os
from pathlib import Path
from dotenv import load_dotenv

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# Cargar variables de entorno
load_dotenv(BASE_DIR.parent / ".env")
load_dotenv(BASE_DIR / ".env")

# Seguridad y Debug
DEBUG = os.getenv("DJANGO_DEBUG", os.getenv("DEBUG", "False")).lower() in {"1", "true", "yes", "t"}
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "development-only-insecure-key")

if not DEBUG and SECRET_KEY == "development-only-insecure-key":
    # Antes esta comprobación nunca se cumplía (la clave por defecto no está vacía).
    # Se avisa en lugar de detener el servidor para no tumbar un despliegue existente:
    # configura DJANGO_SECRET_KEY en Render.
    import warnings

    warnings.warn(
        "DJANGO_SECRET_KEY no está configurada: se usa una clave insegura de desarrollo.",
        RuntimeWarning,
    )

ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]
# Render publica el dominio del servicio en esta variable.
RENDER_EXTERNAL_HOSTNAME = os.getenv("RENDER_EXTERNAL_HOSTNAME")
if RENDER_EXTERNAL_HOSTNAME and RENDER_EXTERNAL_HOSTNAME not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)

# Orígenes HTTPS de confianza para CSRF (necesario detrás del proxy de Render).
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]
if RENDER_EXTERNAL_HOSTNAME:
    CSRF_TRUSTED_ORIGINS.append(f"https://{RENDER_EXTERNAL_HOSTNAME}")

# Aplicaciones instaladas
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "apps.usuarios.apps.UsuariosConfig",
    "apps.evaluaciones.apps.EvaluacionesConfig",
    "apps.intentos.apps.IntentosConfig",
    "apps.monitoreo.apps.MonitoreoConfig",
    "apps.reportes.apps.ReportesConfig",
    "apps.core.apps.CoreConfig",
    "apps.mensajeria.apps.MensajeriaConfig",
    "apps.notificaciones.apps.NotificacionesConfig",
    "apps.revisiones.apps.RevisionesConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.revisiones.middleware.UsuarioActualMiddleware",
    "apps.core.middleware.ForcePasswordChangeMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.mensajeria.context_processors.unread_mensajes_count",
                "apps.core.context_processors.evaluaciones_admin_context",
                "apps.notificaciones.context_processors.notificaciones_no_leidas",
            ]
        },
    }
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# Base de datos unificada (pymysql compatible)
DATABASES = {
    'default': {
        'ENGINE': os.environ.get('DB_ENGINE', 'django.db.backends.mysql'),
        'NAME': os.environ.get('DB_NAME'),
        'USER': os.environ.get('DB_USER'),
        'PASSWORD': os.environ.get('DB_PASSWORD'),
        'HOST': os.environ.get('DB_HOST'),
        'PORT': os.environ.get('DB_PORT', '3306'),
        'OPTIONS': {
            'init_command': "SET sql_mode='STRICT_TRANS_TABLES'",
            **(
                {'ssl': {'ca': os.environ['DB_SSL_CA']}}
                if os.environ.get('DB_SSL_CA')
                else {}
            ),
        },
    }
}

# Conexiones persistentes: con TiDB Cloud (TLS) abrir una por petición añade cientos de
# milisegundos y, con decenas de estudiantes consultando cada pocos segundos, se nota.
DATABASES["default"]["CONN_MAX_AGE"] = int(os.environ.get("DB_CONN_MAX_AGE", "60"))
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True

AUTH_USER_MODEL = "usuarios.User"

PASSWORD_HASHERS = [
    "apps.usuarios.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
    "django.contrib.auth.hashers.ScryptPasswordHasher",
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Internacionalización
LANGUAGE_CODE = "es"
TIME_ZONE = "America/Guayaquil"  # Ecuador continental (UTC-5)
USE_I18N = True
USE_TZ = True

# Archivos Estáticos y Multimedia (CSS, JS, Imágenes)
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

MEDIA_URL = "media/"
MEDIA_ROOT = Path(os.getenv("MEDIA_ROOT", BASE_DIR / "media"))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Autenticación
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

# Django Rest Framework
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.UserRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {"user": "3000/hour"},
}

# Variables de Proctoring
PROCTOR_MEDIUM_THRESHOLD = int(os.getenv("PROCTOR_MEDIUM_THRESHOLD", "20"))
PROCTOR_HIGH_THRESHOLD = int(os.getenv("PROCTOR_HIGH_THRESHOLD", "50"))
PROCTOR_WEIGHT_TAB_HIDDEN = int(os.getenv("PROCTOR_WEIGHT_TAB_HIDDEN", "12"))
PROCTOR_WEIGHT_WINDOW_BLUR = int(os.getenv("PROCTOR_WEIGHT_WINDOW_BLUR", "8"))
PROCTOR_WEIGHT_CAMERA_LOST = int(os.getenv("PROCTOR_WEIGHT_CAMERA_LOST", "20"))
PROCTOR_WEIGHT_MICROPHONE_LOST = int(os.getenv("PROCTOR_WEIGHT_MICROPHONE_LOST", "20"))
PROCTOR_WEIGHT_CAMERA_MUTED = int(os.getenv("PROCTOR_WEIGHT_CAMERA_MUTED", "14"))
PROCTOR_WEIGHT_MICROPHONE_MUTED = int(os.getenv("PROCTOR_WEIGHT_MICROPHONE_MUTED", "14"))

# Correo
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = os.getenv("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").lower() in {"1", "true", "yes"}
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT", "5"))
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "no-reply@example.com")

# Detección de IPs cercanas (opción por evaluación)
# Cuántas entradas contar desde la derecha de X-Forwarded-For para obtener la IP real
# del estudiante (Render/Cloudflare añaden proxies). Ajusta según tu despliegue.
CLIENT_IP_PROXY_HOPS = int(os.getenv("CLIENT_IP_PROXY_HOPS", "3"))
# Prefijo de red para considerar IPs "cercanas" (24 = 256 direcciones IPv4).
NEARBY_IP_IPV4_PREFIX = int(os.getenv("NEARBY_IP_IPV4_PREFIX", "24"))
NEARBY_IP_IPV6_PREFIX = int(os.getenv("NEARBY_IP_IPV6_PREFIX", "64"))

# Seguridad de Cookies
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

if not DEBUG:
    # El proxy HTTPS (Render) indica el protocolo original en esta cabecera.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_HSTS_SECONDS = int(os.getenv("DJANGO_HSTS_SECONDS", str(60 * 60 * 24 * 30)))
    SECURE_SSL_REDIRECT = os.getenv("DJANGO_SSL_REDIRECT", "True").lower() in {"1", "true", "yes"}
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
