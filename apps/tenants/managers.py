from __future__ import annotations

from typing import Any

from django.db import models

from . import context


class TenantQuerySet(models.QuerySet):
    def for_company(self, company: Any) -> TenantQuerySet:
        return self.filter(company_id=getattr(company, "pk", company))


class TenantManager(models.Manager.from_queryset(TenantQuerySet)):  # type: ignore[misc]
    """Default manager for company-owned models: always scoped to the current company.

    With no company context it raises (fails closed). Inside :func:`platform_context` it
    returns every company's rows. Use ``Model.all_objects`` only where a platform context
    is explicitly intended.
    """

    def get_queryset(self) -> TenantQuerySet:
        qs = super().get_queryset()
        if context.is_platform():
            return qs
        return qs.filter(company_id=context.require_company_id())
