"""Deciding and changing which features a company uses."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.audit.services import log_action
from apps.core.exceptions import FeatureDisabled, InvalidInput, NotAllowed
from apps.tenants import context
from apps.tenants.models import Company

from .models import CompanyFeature
from .registry import FeatureDef, features


@dataclass
class FeatureState:
    definition: FeatureDef
    enabled: bool
    in_plan: bool
    effective_from: date | None
    config: dict[str, Any]
    scheduled: list[dict[str, Any]]


def _company(company: Any = None) -> Company:
    if isinstance(company, Company):
        return company
    company_id = company if company is not None else context.require_company_id()
    return Company.objects.select_related("plan").get(pk=company_id)


def _latest(company: Company, key: str, on: date) -> CompanyFeature | None:
    return (CompanyFeature.all_objects.filter(company=company, key=key, effective_from__lte=on)
            .order_by("-effective_from", "-id").first())


def in_plan(company: Company, key: str) -> bool:
    d = features.get(key)
    if d.core:
        return True
    return company.plan is None or company.plan.allows(key)


def is_enabled(key: str, company: Any = None, on: date | None = None) -> bool:
    """Whether ``key`` is on for the company on a date (today by default).

    Core features are always on. A feature is on only if its own switch is on, its plan
    allows it and every feature it requires is on.
    """
    d = features.get(key)
    if d.core:
        return True
    if not d.available:
        return False
    company = _company(company)
    on = on or timezone.localdate()
    if not in_plan(company, key):
        return False
    row = _latest(company, key, on)
    enabled = row.enabled if row is not None else d.default_enabled
    return enabled and all(is_enabled(r, company, on) for r in d.requires)


def config_for(key: str, company: Any = None, on: date | None = None) -> dict[str, Any]:
    company = _company(company)
    row = _latest(company, key, on or timezone.localdate())
    return dict(row.config) if row else {}


def require(key: str, company: Any = None) -> None:
    if not is_enabled(key, company):
        d = features.get(key)
        raise FeatureDisabled(f"{d.name} is not switched on for this company",
                              details={"feature": key})


def state(company: Any = None, on: date | None = None) -> list[FeatureState]:
    company = _company(company)
    on = on or timezone.localdate()
    result = []
    for d in features:
        row = None if d.core else _latest(company, d.key, on)
        future = CompanyFeature.all_objects.filter(company=company, key=d.key,
                                                   effective_from__gt=on)
        result.append(FeatureState(
            definition=d,
            enabled=is_enabled(d.key, company, on),
            in_plan=in_plan(company, d.key),
            effective_from=row.effective_from if row else None,
            config=dict(row.config) if row else {},
            scheduled=[{"enabled": f.enabled, "effective_from": f.effective_from}
                       for f in future.order_by("effective_from")],
        ))
    return result


@transaction.atomic
def set_feature(key: str, enabled: bool, *, company: Any = None,
                effective_from: date | None = None, config: dict[str, Any] | None = None,
                by: Any = None, note: str = "") -> CompanyFeature:
    """Switch a feature on or off for a company from a date (today by default)."""
    if key not in features:
        raise InvalidInput(f"Unknown feature {key!r}", code="unknown_feature")
    d = features.get(key)
    if d.core:
        raise NotAllowed(f"{d.name} is part of the core platform and cannot be switched off",
                         code="core_feature")
    company = _company(company)
    today = timezone.localdate()
    effective_from = effective_from or today
    if effective_from < today:
        raise InvalidInput("Feature changes cannot be backdated", code="backdated")
    if enabled:
        if not d.available:
            raise FeatureDisabled(f"{d.name} is not available yet", code="not_available",
                                  details={"feature": key})
        if not in_plan(company, key):
            raise FeatureDisabled(f"{d.name} is not included in the company's plan",
                                  code="not_in_plan", details={"feature": key})
        off = [r for r in d.requires if not is_enabled(r, company, effective_from)]
        if off:
            raise NotAllowed(f"Switch on {', '.join(off)} first", code="requires_feature",
                             details={"requires": off})
    else:
        dependents = [o.key for o in features if key in o.requires
                      and is_enabled(o.key, company, effective_from)]
        if dependents:
            raise NotAllowed(f"Switch off {', '.join(dependents)} first",
                             code="feature_in_use", details={"dependents": dependents})
    previous = _latest(company, key, effective_from)
    row, _ = CompanyFeature.all_objects.update_or_create(
        company=company, key=key, effective_from=effective_from,
        defaults={"enabled": enabled,
                  "config": config if config is not None else (previous.config if previous else {}),
                  "changed_by": by, "note": note},
    )
    log_action("feature.changed", company=company, actor=by, target=row,
               changes={"key": key, "enabled": enabled, "effective_from": str(effective_from)})
    return row


def enable_plan_defaults(company: Company, *, by: Any = None) -> None:
    """On sign-up: switch on default features the plan allows (email and in-app)."""
    for d in features:
        if d.default_enabled and not d.core and in_plan(company, d.key):
            if not CompanyFeature.all_objects.filter(company=company, key=d.key).exists():
                CompanyFeature.all_objects.create(company=company, key=d.key, enabled=True,
                                                  changed_by=by, note="plan default")
