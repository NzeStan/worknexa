from typing import Any

from django.core.checks import Error, Tags, Warning, register


@register(Tags.database)
def rls_checks(app_configs: Any = None, databases: Any = None, **kwargs: Any) -> list[Any]:
    """Superusers silently bypass row-level security; the app must use an ordinary role."""
    if not databases:
        return []
    from django.conf import settings
    from django.db import connection

    if connection.vendor != "postgresql" or not settings.WORKNEXA_ENFORCE_RLS:
        return []
    issues: list[Any] = []
    with connection.cursor() as cursor:
        cursor.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        row = cursor.fetchone()
    if row and (row[0] or row[1]):
        issues.append(Error(
            "The database user is a superuser or has BYPASSRLS, so row-level security does "
            "not protect company data.",
            hint="Connect as an ordinary role that owns the tables (see README, Database).",
            id="worknexa.E001"))
    from .rls import missing_rls

    missing = missing_rls()
    if missing:
        issues.append(Warning(f"Row-level security is missing on: {', '.join(missing)}",
                              hint="Run 'python manage.py migrate' to apply the policies.",
                              id="worknexa.W001"))
    return issues
