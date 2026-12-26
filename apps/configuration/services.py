"""Resolving and changing settings.

Resolution, most specific first, each layer taking its latest version on or before the date:

1. employee value      (scope=employee, scope_ref=<employee uuid>)
2. group values        (scope=group, in the order the caller lists the groups)
3. company value       (scope=company)
4. industry template   (the company's SettingTemplate, if any)
5. platform override   (PlatformSettingValue)
6. code default        (SettingDef.default)
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.audit.services import log_action
from apps.core.exceptions import InvalidInput, NotAllowed
from apps.tenants import context
from apps.tenants.models import Company

from .models import PlatformSettingValue, SettingTemplateValue, SettingValue
from .registry import COMPANY, EMPLOYEE, GROUP, SettingDef, settings_registry


@dataclass(frozen=True)
class Resolved:
    key: str
    value: Any
    layer: str  # employee | group | company | template | platform | default
    scope_ref: str
    effective_from: date | None


def _definition(key: str) -> SettingDef:
    try:
        return settings_registry.get(key)
    except KeyError:
        raise InvalidInput(f"Unknown setting {key!r}", code="unknown_setting") from None


def _company(company: Any) -> Company:
    if isinstance(company, Company):
        return company
    company_id = company if company is not None else context.require_company_id()
    return Company.objects.get(pk=company_id)


def _employee_ref(employee: Any) -> str | None:
    if employee is None:
        return None
    return str(getattr(employee, "uuid", employee))


def resolve_detail(key: str, *, company: Any = None, on: date | None = None,
                   groups: Sequence[str] = (), employee: Any = None) -> Resolved:
    d = _definition(key)
    company = _company(company)
    on = on or timezone.localdate()
    rows = SettingValue.all_objects.filter(company=company, key=key, effective_from__lte=on)

    emp_ref = _employee_ref(employee)
    if emp_ref and EMPLOYEE in d.scopes:
        row = rows.filter(scope=EMPLOYEE, scope_ref=emp_ref).order_by("-effective_from").first()
        if row:
            return Resolved(key, d.parse(row.value), "employee", emp_ref, row.effective_from)
    if GROUP in d.scopes:
        for ref in groups:
            row = rows.filter(scope=GROUP, scope_ref=ref).order_by("-effective_from").first()
            if row:
                return Resolved(key, d.parse(row.value), "group", ref, row.effective_from)
    row = rows.filter(scope=COMPANY, scope_ref="").order_by("-effective_from").first()
    if row:
        return Resolved(key, d.parse(row.value), "company", "", row.effective_from)
    if company.setting_template_id:
        trow = (SettingTemplateValue.objects
                .filter(template_id=company.setting_template_id, key=key, effective_from__lte=on)
                .order_by("-effective_from").first())
        if trow:
            return Resolved(key, d.parse(trow.value), "template", "", trow.effective_from)
    prow = (PlatformSettingValue.objects.filter(key=key, effective_from__lte=on)
            .order_by("-effective_from").first())
    if prow:
        return Resolved(key, d.parse(prow.value), "platform", "", prow.effective_from)
    return Resolved(key, d.parse(d.clean(d.default) if d.default is not None else None),
                    "default", "", None)


def resolve(key: str, **kwargs: Any) -> Any:
    """The value of a setting for a company (and optionally groups/employee) on a date."""
    return resolve_detail(key, **kwargs).value


def resolve_many(keys: Iterable[str] | None = None, **kwargs: Any) -> dict[str, Resolved]:
    keys = list(keys) if keys is not None else settings_registry.keys()
    return {k: resolve_detail(k, **kwargs) for k in keys}


@transaction.atomic
def set_value(key: str, value: Any, *, company: Any = None, scope: str = COMPANY,
              scope_ref: str = "", effective_from: date | None = None, by: Any = None,
              note: str = "", allow_backdate: bool = False) -> SettingValue:
    """Record a new dated value.

    * Values dated today or later can be changed again until their date passes.
    * Past versions are history and never change; backdating needs ``allow_backdate``.
    """
    d = _definition(key)
    if scope not in d.scopes:
        raise InvalidInput(f"{d.label} cannot be set per {scope}", code="scope_not_allowed",
                           details={"allowed": list(d.scopes)})
    if scope == COMPANY:
        scope_ref = ""
    elif not scope_ref:
        raise InvalidInput(f"A {scope} reference is required", code="scope_ref_required")
    company = _company(company)
    today = timezone.localdate()
    effective_from = effective_from or today
    if effective_from < today and not allow_backdate:
        raise InvalidInput("Settings cannot be backdated without permission", code="backdated")
    cleaned = d.clean(value)
    existing = SettingValue.all_objects.filter(company=company, key=key, scope=scope,
                                               scope_ref=scope_ref,
                                               effective_from=effective_from).first()
    if existing and effective_from < today:
        raise NotAllowed("That version is already in effect and is kept as history; "
                         "set a new effective date", code="history_locked")
    before = resolve(key, company=company, on=effective_from,
                     groups=[scope_ref] if scope == GROUP else (),
                     employee=scope_ref if scope == EMPLOYEE else None)
    if existing:
        existing.value, existing.changed_by, existing.note = cleaned, by, note
        existing.save(update_fields=["value", "changed_by", "note", "updated_at"])
        row = existing
    else:
        row = SettingValue.all_objects.create(company=company, key=key, scope=scope,
                                              scope_ref=scope_ref, value=cleaned,
                                              effective_from=effective_from, changed_by=by,
                                              note=note)
    log_action("setting.changed", company=company, actor=by, target=row,
               changes={"key": key, "scope": scope, "scope_ref": scope_ref,
                        "from": before, "to": cleaned,
                        "effective_from": effective_from})
    return row


@transaction.atomic
def clear_value(key: str, *, company: Any = None, scope: str = COMPANY, scope_ref: str = "",
                effective_from: date, by: Any = None) -> None:
    """Remove a version that has not started yet (a scheduled change)."""
    company = _company(company)
    if effective_from <= timezone.localdate():
        raise NotAllowed("Only future versions can be removed; set a new value instead",
                         code="history_locked")
    deleted, _ = SettingValue.all_objects.filter(
        company=company, key=key, scope=scope, scope_ref=scope_ref if scope != COMPANY else "",
        effective_from=effective_from).delete()
    if deleted:
        log_action("setting.cleared", company=company, actor=by,
                   changes={"key": key, "scope": scope, "scope_ref": scope_ref,
                            "effective_from": effective_from})
