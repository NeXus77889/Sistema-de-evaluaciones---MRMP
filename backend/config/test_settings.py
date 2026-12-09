from config.settings import *

# El cliente de pruebas usa HTTP.
SECURE_SSL_REDIRECT = False


DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}