from cryptography.fernet import Fernet

from .base import *  # noqa: F403
from .base import env

DEBUG = False
SECRET_KEY = "test-secret-key-that-is-long-enough-for-hs256"
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
FIELD_ENCRYPTION_KEYS = [Fernet.generate_key().decode()]
FINGERPRINT_ATTENDANCE = {**FINGERPRINT_ATTENDANCE,  # noqa: F405
                          "TEMPLATE_ENCRYPTION_KEYS": [Fernet.generate_key().decode()],
                          "TASK_BACKEND": "sync"}
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
NOTIFICATION_BACKENDS = {
    "email": "apps.notifications.backends.EmailBackend",
    "sms": "apps.notifications.backends.MemoryBackend",
    "whatsapp": "apps.notifications.backends.MemoryBackend",
    "in_app": "apps.notifications.backends.InAppBackend",
}
DATABASES = {
    "default": env.db(
        "DATABASE_URL", default="postgres://worknexa:worknexa@localhost:5432/worknexa"
    )
}
DATABASES["default"]["ATOMIC_REQUESTS"] = True
