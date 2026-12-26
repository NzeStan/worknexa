"""Base settings shared by every environment."""

from datetime import timedelta
from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env", overwrite=False)

SECRET_KEY = env("DJANGO_SECRET_KEY", default="insecure-dev-key-change-me")
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # third party
    "rest_framework",
    "django_filters",
    "drf_spectacular",
    # WorkNexa: order matters only for readability
    "apps.core",
    "apps.tenants",
    "apps.accounts",
    "apps.audit",
    "apps.features",
    "apps.configuration",
    "apps.rules",
    "apps.permissions",
    "apps.approvals",
    "apps.imports",
    "apps.organisation",
    "apps.employees",
    "apps.notifications",
    "apps.attendance",
    "apps.leave",
    "apps.payroll",
    "apps.payments",
    "apps.portal",
    "apps.grievances",
    # attendance engine (Step 2): after apps.attendance, whose model it links to
    "fingerprint_attendance",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Clears any tenant context left over from a previous request on this thread.
    "apps.tenants.middleware.TenantContextMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {
    "default": env.db("DATABASE_URL", default="postgres://worknexa:worknexa@localhost:5432/worknexa")
}
DATABASES["default"]["ATOMIC_REQUESTS"] = True

AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    # answers the attendance package's model permissions from WorkNexa roles
    "apps.attendance.permissions.AttendancePermissionBackend",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
     "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Africa/Lagos"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------- REST
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_FILTER_BACKENDS": ["django_filters.rest_framework.DjangoFilterBackend"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.LimitOffsetPagination",
    "PAGE_SIZE": 50,
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "apps.core.exceptions.exception_handler",
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=30),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
}

SPECTACULAR_SETTINGS = {
    # Several models have their own "status", "kind" or "scope" choices; name each clearly
    # (see config/schema_enums.py).
    "ENUM_NAME_OVERRIDES": {
        "EmployeeStatusEnum": "config.schema_enums.EMPLOYEE_STATUS",
        "RequestStatusEnum": "config.schema_enums.REQUEST_STATUS",
        "ImportStatusEnum": "config.schema_enums.IMPORT_STATUS",
        "NotificationStatusEnum": "config.schema_enums.NOTIFICATION_STATUS",
        "SettingScopeEnum": "config.schema_enums.SETTING_SCOPE",
        "GroupOrEmployeeEnum": "config.schema_enums.GROUP_OR_EMPLOYEE",
        "LeaveLedgerKindEnum": "config.schema_enums.LEAVE_LEDGER_KIND",
        "PayComponentKindEnum": "config.schema_enums.PAY_COMPONENT_KIND",
        "PayVariableKindEnum": "config.schema_enums.PAY_VARIABLE_KIND",
        "PayBasisEnum": "config.schema_enums.PAY_BASIS",
        "PayrollRunStatusEnum": "config.schema_enums.PAYROLL_RUN_STATUS",
        "PayrollLineStatusEnum": "config.schema_enums.PAYROLL_LINE_STATUS",
    },
    "TITLE": "WorkNexa API",
    "DESCRIPTION": "Multi-company HR, attendance and payroll platform. Send the company to act for "
    "in the X-Company-ID header.",
    "VERSION": "0.1.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "DEFAULT_GENERATOR_CLASS": "apps.core.schema.TenantSafeSchemaGenerator",
    "COMPONENT_SPLIT_REQUEST": True,
}

# ---------------------------------------------------------------- Celery
CELERY_BROKER_URL = env("REDIS_URL", default="redis://localhost:6379/0")
CELERY_RESULT_BACKEND = None
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER", default=False)
CELERY_TASK_ACKS_LATE = True
CELERY_TIMEZONE = TIME_ZONE

# ---------------------------------------------------------------- WorkNexa
# Fernet keys; the first encrypts, every key decrypts (rotation).
FIELD_ENCRYPTION_KEYS = env.list("FIELD_ENCRYPTION_KEYS", default=[])

# Row-level security on every company-owned table (PostgreSQL only).
WORKNEXA_ENFORCE_RLS = env.bool("WORKNEXA_ENFORCE_RLS", default=True)

# Upload limits for the template import engine.
IMPORT_MAX_BYTES = env.int("IMPORT_MAX_BYTES", default=10 * 1024 * 1024)
IMPORT_MAX_ROWS = env.int("IMPORT_MAX_ROWS", default=20000)

EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="WorkNexa <no-reply@worknexa.local>")
NOTIFICATION_BACKENDS = {
    "email": "apps.notifications.backends.EmailBackend",
    "sms": env("SMS_BACKEND", default="apps.notifications.backends.ConsoleBackend"),
    "whatsapp": env("WHATSAPP_BACKEND", default="apps.notifications.backends.ConsoleBackend"),
    "in_app": "apps.notifications.backends.InAppBackend",
}

# ---------------------------------------------------------------- Attendance (Step 2)
# django-fingerprint-attendance, plugged in through its extension points (docs/adr/0004).
FINGERPRINT_ATTENDANCE = {
    # The package's enrollees link to a WorkNexa mirror of each employee (apps.attendance).
    "EMPLOYEE_MODEL": "attendance.AttendanceIdentity",
    "EMPLOYEE_LOOKUP_FIELD": "employee_number",
    "EMPLOYEE_DISPLAY_FIELD": "display_name",
    # Owner key = company UUID; one company never sees another's devices, people or days.
    "OWNER_RESOLVER": "apps.attendance.integration.WorkNexaOwnerResolver",
    "APPROVAL_BACKEND": "apps.attendance.integration.WorkNexaApprovalBackend",
    "ABSENCE_PROVIDER": "apps.attendance.integration.WorkNexaAbsenceProvider",
    "POLICY_GROUP_RESOLVER": "apps.attendance.integration.policy_group",
    # Package API: WorkNexa company scoping, roles and feature switches.
    "API_PERMISSION_CLASSES": ["apps.attendance.permissions.AttendanceAccess"],
    "VIEWSET_OVERRIDES": {
        prefix: f"apps.attendance.viewsets.{name}" for prefix, name in {
            "device-groups": "DeviceGroupViewSet", "devices": "DeviceViewSet",
            "enrollees": "EnrolleeViewSet", "consents": "ConsentRecordViewSet",
            "templates": "FingerprintTemplateViewSet",
            "enrollment-sessions": "EnrollmentSessionViewSet",
            "enrollment-agents": "EnrollmentAgentViewSet", "commands": "DeviceCommandViewSet",
            "punches": "PunchViewSet", "attendance-days": "AttendanceDayViewSet",
            "attendance-adjustments": "AttendanceAdjustmentViewSet",
            "attendance-policies": "AttendancePolicyViewSet",
            "attendance-periods": "AttendancePeriodViewSet",
            "attendance-imports": "AttendanceImportViewSet", "holidays": "HolidayViewSet",
            "work-schedules": "WorkScheduleViewSet",
            "shift-assignments": "ShiftAssignmentViewSet",
            "webhooks": "WebhookEndpointViewSet", "webhook-deliveries": "WebhookDeliveryViewSet",
            "device-events": "DeviceEventLogViewSet", "audit-log": "AuditLogViewSet",
        }.items()
    },
    "API_URL_PREFIX": "api/attendance/",
    "TEMPLATE_ENCRYPTION_KEYS": env.list("FPA_TEMPLATE_ENCRYPTION_KEYS", default=[]),
    "ATTENDANCE_TIMEZONE": TIME_ZONE,
    # "sync" runs work inline; use "celery" in production (FPA_TASK_BACKEND=celery).
    "TASK_BACKEND": env("FPA_TASK_BACKEND", default="sync"),
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}


# --------------------------------------------------------------------------- payments
# WorkNexa never holds client funds (docs/adr/0005). Provider payouts run from each company's
# own provider account and stay off until the operator turns them on (after the provider's
# review and static-IP whitelisting).
WORKNEXA_MONNIFY_ENABLED = env.bool("WORKNEXA_MONNIFY_ENABLED", default=False)
WORKNEXA_OPAY_ENABLED = False  # not built yet
MONNIFY_BASE_URLS = {
    "sandbox": env("MONNIFY_SANDBOX_URL", default="https://sandbox.monnify.com"),
    "live": env("MONNIFY_LIVE_URL", default="https://api.monnify.com"),
}
MONNIFY_TIMEOUT_SECONDS = env.int("MONNIFY_TIMEOUT_SECONDS", default=30)

CELERY_BEAT_SCHEDULE = {
    "refresh-provider-payouts": {
        "task": "apps.payments.tasks.refresh_open_batches",
        "schedule": 15 * 60,
    },
}

# --------------------------------------------------------------------------- SMS / WhatsApp
# Set SMS_BACKEND=apps.notifications.backends.TermiiBackend and
# WHATSAPP_BACKEND=apps.notifications.backends.TermiiWhatsAppBackend to send through Termii.
TERMII_API_KEY = env("TERMII_API_KEY", default="")
TERMII_SENDER_ID = env("TERMII_SENDER_ID", default="")
TERMII_BASE_URL = env("TERMII_BASE_URL", default="https://api.ng.termii.com")
