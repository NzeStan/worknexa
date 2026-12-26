from typing import Any

from django.apps import AppConfig
from django.db.models.signals import post_migrate


def _apply_rls(sender: Any, **kwargs: Any) -> None:
    from .rls import apply_rls

    apply_rls(kwargs.get("using"))


class TenantsConfig(AppConfig):
    name = "apps.tenants"
    label = "tenants"

    def ready(self) -> None:
        # Runs after every migrate (including test database creation); idempotent.
        post_migrate.connect(_apply_rls, dispatch_uid="worknexa_apply_rls")
        from . import checks  # noqa: F401  registers the RLS system checks
