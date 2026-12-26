"""Employee lifecycle: create, dated job changes, custom fields, settings lookups."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.audit.services import log_action
from apps.configuration import services as config
from apps.core.exceptions import InvalidInput, NotAllowed
from apps.tenants import context
from apps.tenants.models import Company

from .models import Assignment, CustomFieldDefinition, Employee

ASSIGNMENT_FIELDS = ("department", "location", "designation", "grade", "category", "supervisor",
                     "pay_group", "note")


# --------------------------------------------------------------------------- lookups


def current_assignment(employee: Employee, on: date | None = None) -> Assignment | None:
    on = on or timezone.localdate()
    return (Assignment.all_objects.filter(employee=employee, effective_from__lte=on)
            .exclude(effective_to__lt=on)
            .select_related("department", "location", "designation", "grade", "category")
            .order_by("-effective_from").first())


def is_in_team(employee: Employee, lead_id: int, on: date | None = None,
               max_depth: int = 20) -> bool:
    """True if ``employee`` reports, directly or indirectly, to employee ``lead_id``."""
    seen: set[int] = set()
    current: Employee | None = employee
    for _ in range(max_depth):
        a = current_assignment(current, on) if current else None
        if a is None or a.supervisor_id is None or a.supervisor_id in seen:
            return False
        if a.supervisor_id == lead_id:
            return True
        seen.add(a.supervisor_id)
        current = Employee.all_objects.filter(pk=a.supervisor_id).first()
    return False


def _current_rows(on: date | None = None) -> Any:
    on = on or timezone.localdate()
    return (Assignment.objects.filter(effective_from__lte=on)
            .exclude(effective_to__lt=on))


def team_member_ids(lead_id: int, on: date | None = None) -> set[int]:
    """Everyone reporting to ``lead_id`` directly or indirectly (current job records)."""
    rows = _current_rows(on).values_list("employee_id", "supervisor_id")
    reports: dict[int, set[int]] = {}
    for emp_id, sup_id in rows:
        if sup_id:
            reports.setdefault(sup_id, set()).add(emp_id)
    result: set[int] = set()
    frontier = {lead_id}
    while frontier:
        nxt = set()
        for f in frontier:
            nxt |= reports.get(f, set()) - result
        result |= nxt
        frontier = nxt
    result.discard(lead_id)
    return result


def employee_ids_in_departments(department_ids: set[int], on: date | None = None) -> set[int]:
    return set(_current_rows(on).filter(department_id__in=department_ids)
               .values_list("employee_id", flat=True))


def visible_employee_ids(reach: Any) -> set[int] | None:
    """Employee ids a permission reach covers; None means everyone."""
    if reach.everyone:
        return None
    ids = set(reach.self_employee_ids)
    for lead in reach.team_of:
        ids |= team_member_ids(lead) | {lead}
    if reach.department_ids:
        ids |= employee_ids_in_departments(reach.department_ids)
    return ids


def setting(key: str, employee: Employee, on: date | None = None) -> Any:
    """Resolve a setting for an employee: their own value, then their groups, then company."""
    a = current_assignment(employee, on)
    return config.resolve(key, company=employee.company_id, on=on,
                          groups=a.groups() if a else (), employee=employee)


# --------------------------------------------------------------------------- custom fields


def clean_custom_fields(values: dict[str, Any] | None, *, existing: dict[str, Any] | None = None,
                        partial: bool = False) -> dict[str, Any]:
    """Validate values against the company's active field definitions."""
    values = dict(values or {})
    definitions = {d.key: d for d in CustomFieldDefinition.objects.filter(is_active=True)}
    unknown = sorted(set(values) - set(definitions))
    if unknown:
        raise InvalidInput(f"Unknown custom fields: {', '.join(unknown)}",
                           code="unknown_custom_field")
    result = dict(existing or {})
    errors: dict[str, str] = {}
    for key, d in definitions.items():
        if key not in values:
            if not partial and d.required and result.get(key) in (None, ""):
                errors[key] = "This field is required"
            continue
        raw = values[key]
        if raw in (None, ""):
            if d.required:
                errors[key] = "This field is required"
            else:
                result.pop(key, None)
            continue
        try:
            result[key] = _clean_custom(d, raw)
        except (ValueError, InvalidOperation) as exc:
            errors[key] = str(exc) or "Invalid value"
    if errors:
        raise InvalidInput("Some custom fields are invalid", code="invalid_custom_fields",
                           details=errors)
    return result


def _clean_custom(d: CustomFieldDefinition, raw: Any) -> Any:
    t = d.field_type
    if t == "text":
        return str(raw).strip()
    if t == "number":
        if isinstance(raw, bool):
            raise ValueError("Enter a number")
        return str(Decimal(str(raw)))
    if t == "date":
        return date.fromisoformat(str(raw)).isoformat()
    if t == "boolean":
        s = str(raw).strip().lower()
        if isinstance(raw, bool):
            return raw
        if s in ("true", "yes", "1"):
            return True
        if s in ("false", "no", "0"):
            return False
        raise ValueError("Enter yes or no")
    if t == "choice":
        s = str(raw).strip()
        if s not in d.choices:
            raise ValueError(f"Choose one of: {', '.join(d.choices)}")
        return s
    raise ValueError("Unsupported field type")


# --------------------------------------------------------------------------- create and change


def _check_plan_limit(extra: int = 1) -> None:
    company = Company.objects.select_related("plan").get(pk=context.require_company_id())
    limit = company.plan.max_employees if company.plan else None
    if limit is not None:
        active = Employee.objects.exclude(status=Employee.Status.EXITED).count()
        if active + extra > limit:
            raise NotAllowed(f"Your plan allows up to {limit} active employees; upgrade to add "
                             "more", code="plan_employee_limit", details={"limit": limit})


def next_employee_number() -> str:
    prefix = config.resolve("employees.number_prefix")
    n = Employee.objects.filter(employee_number__startswith=f"{prefix}-").count() + 1
    while Employee.objects.filter(employee_number=f"{prefix}-{n:05d}").exists():
        n += 1
    return f"{prefix}-{n:05d}"


@transaction.atomic
def create_employee(*, by: Any = None, assignment: dict[str, Any] | None = None,
                    custom_fields: dict[str, Any] | None = None, **data: Any) -> Employee:
    _check_plan_limit()
    if not data.get("employee_number"):
        data["employee_number"] = next_employee_number()
    employee = Employee(**data)
    employee.custom_fields = clean_custom_fields(custom_fields)
    employee.save()
    if assignment is not None:
        start = assignment.pop("effective_from", None) or employee.hire_date
        change_assignment(employee, effective_from=start, by=by, _audit=False, **assignment)
    log_action("employee.created", actor=by, target=employee,
               changes={"employee_number": employee.employee_number})
    return employee


@transaction.atomic
def change_assignment(employee: Employee, *, effective_from: date, by: Any = None,
                      _audit: bool = True, **changes: Any) -> Assignment:
    """Start a new job record from a date, carrying over anything not changed."""
    unknown = set(changes) - set(ASSIGNMENT_FIELDS)
    if unknown:
        raise InvalidInput(f"Unknown assignment fields: {', '.join(sorted(unknown))}")
    supervisor = changes.get("supervisor")
    if supervisor is not None and supervisor.pk == employee.pk:
        raise InvalidInput("An employee cannot supervise themselves", code="self_supervisor")
    later = Assignment.objects.filter(employee=employee, effective_from__gt=effective_from)
    if later.exists():
        raise NotAllowed("A later job change already exists; change or remove it first",
                         code="later_assignment_exists")
    previous = current_assignment(employee, effective_from)
    values = {f: getattr(previous, f) for f in ASSIGNMENT_FIELDS} if previous else {}
    values.update(changes)
    if previous and previous.effective_from == effective_from:
        for k, v in values.items():
            setattr(previous, k, v)
        previous.save()
        new = previous
    else:
        if previous:
            previous.effective_to = effective_from - timedelta(days=1)
            previous.save(update_fields=["effective_to", "updated_at"])
        new = Assignment.objects.create(employee=employee, effective_from=effective_from,
                                        **values)
    if _audit:
        log_action("employee.assignment_changed", actor=by, target=employee,
                   changes={"effective_from": effective_from,
                            "fields": sorted(changes)})
    return new
