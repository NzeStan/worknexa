"""The employee template: records, first job assignment and custom fields in one file."""

from __future__ import annotations

from datetime import date
from typing import Any

from apps.core.exceptions import DomainError
from apps.imports.spec import Column, ImportContext, ImportSpec, register
from apps.organisation.models import (
    Department,
    Designation,
    EmploymentCategory,
    Grade,
    Location,
)

from . import services
from .models import CustomFieldDefinition, Employee

REFS = {
    "department_code": ("department", Department),
    "location_code": ("location", Location),
    "designation_code": ("designation", Designation),
    "grade_code": ("grade", Grade),
    "category_code": ("category", EmploymentCategory),
}
CF_PREFIX = "cf_"


@register
class EmployeeSpec(ImportSpec):
    key = "employees"
    title = "Employees"
    description = ("One row per employee. Re-uploading an existing employee number updates "
                   "the record; changed job details start a new job record from the hire date "
                   "or today. Custom fields appear as columns starting with cf_.")
    unique_columns = ("employee_number", "email")

    BASE = [
        Column("employee_number", "Employee number", required=True, max_length=40,
               example="EMP-00001"),
        Column("first_name", "First name", required=True, max_length=80, example="Ada"),
        Column("last_name", "Last name", required=True, max_length=80, example="Okafor"),
        Column("other_names", "Other names", max_length=120, example=""),
        Column("email", "Email", kind="email", example="ada.okafor@example.com"),
        Column("phone", "Phone", max_length=30, example="08030000000"),
        Column("gender", "Gender", max_length=20, example="female"),
        Column("date_of_birth", "Date of birth", kind="date", example="1994-05-17"),
        Column("hire_date", "Hire date", kind="date", required=True, example="2026-01-05"),
        Column("department_code", "Department code", example="ENG"),
        Column("location_code", "Location code", example="PHC"),
        Column("designation_code", "Designation code", example="TECH"),
        Column("grade_code", "Grade code", example="G3"),
        Column("category_code", "Employment category code", example="DAILY"),
        Column("supervisor_number", "Supervisor's employee number", example="",
               help="Employee number of the person they report to (may be in this file)"),
        Column("pay_group", "Pay group", max_length=60, example="daily-site",
               help="Your own pay group key, e.g. monthly or daily-site"),
    ]

    def columns(self, ctx: ImportContext | None = None) -> list[Column]:
        cols = list(self.BASE)
        defs = CustomFieldDefinition.objects.filter(is_active=True) if ctx else []
        for d in defs:
            kind = {"number": "decimal", "date": "date", "boolean": "bool",
                    "choice": "choice"}.get(d.field_type, "str")
            cols.append(Column(f"{CF_PREFIX}{d.key}", d.label, kind=kind, required=d.required,
                               choices=tuple(d.choices), help=d.help_text))
        return cols

    def _ref_codes(self, ctx: ImportContext, model: Any) -> set[str]:
        key = f"codes:{model.__name__}"
        if key not in ctx.cache:
            ctx.cache[key] = set(model.objects.values_list("code", flat=True))
        return ctx.cache[key]

    def validate(self, row: dict[str, Any], ctx: ImportContext) -> dict[str, str]:
        errors = {}
        for column, (_, model) in REFS.items():
            code = row.get(column)
            if code and code not in self._ref_codes(ctx, model):
                errors[column] = f"No {model._meta.verbose_name} with code {code!r}"
        sup = row.get("supervisor_number")
        if sup:
            if sup == row["employee_number"]:
                errors["supervisor_number"] = "An employee cannot supervise themselves"
            elif (sup not in ctx.file_values("employee_number")
                  and not Employee.objects.filter(employee_number=sup).exists()):
                errors["supervisor_number"] = f"No employee with number {sup!r}"
        email = row.get("email")
        if email and Employee.objects.filter(email__iexact=email).exclude(
                employee_number=row["employee_number"]).exists():
            errors["email"] = "Another employee already uses this email"
        return errors

    def commit_rows(self, rows: list[dict[str, Any]], ctx: ImportContext) -> dict[str, int]:
        new_count = sum(1 for r in rows
                        if not Employee.objects.filter(employee_number=r["employee_number"])
                        .exists())
        services._check_plan_limit(extra=new_count)
        refs = {col: {o.code: o for o in model.objects.all()} for col, (_, model) in REFS.items()}
        created = updated = 0
        people: dict[str, Employee] = {}
        for row in rows:  # pass 1: people and their job details
            custom = {k[len(CF_PREFIX):]: v for k, v in row.items()
                      if k.startswith(CF_PREFIX) and v is not None}
            fields = {k: row.get(k) or "" for k in ("first_name", "last_name", "other_names",
                                                     "email", "phone", "gender")}
            fields["date_of_birth"] = row.get("date_of_birth")
            fields["hire_date"] = date.fromisoformat(row["hire_date"])
            assignment = {attr: refs[col].get(row[col]) if row.get(col) else None
                          for col, (attr, _) in REFS.items()}
            assignment["pay_group"] = row.get("pay_group") or ""
            employee = Employee.objects.filter(employee_number=row["employee_number"]).first()
            try:
                if employee is None:
                    employee = services.create_employee(
                        by=ctx.user, employee_number=row["employee_number"],
                        custom_fields=custom, assignment=dict(assignment), **fields)
                    created += 1
                else:
                    for k, v in fields.items():
                        setattr(employee, k, v)
                    employee.custom_fields = services.clean_custom_fields(
                        custom, existing=employee.custom_fields, partial=True)
                    employee.save()
                    self._update_assignment(employee, assignment, ctx)
                    updated += 1
            except DomainError as exc:
                raise DomainError(f"Row for {row['employee_number']}: {exc.message}",
                                  code=exc.code, details=exc.details) from exc
            people[row["employee_number"]] = employee
        for row in rows:  # pass 2: supervisors (they may be in the same file)
            sup_number = row.get("supervisor_number")
            employee = people[row["employee_number"]]
            supervisor = (people.get(sup_number) or Employee.objects.filter(
                employee_number=sup_number).first()) if sup_number else None
            current = services.current_assignment(employee)
            if current is None:
                if supervisor is not None:
                    services.change_assignment(employee, effective_from=employee.hire_date,
                                               by=ctx.user, supervisor=supervisor)
            elif current.supervisor_id != (supervisor.pk if supervisor else None):
                current.supervisor = supervisor
                current.save(update_fields=["supervisor", "updated_at"])
        return {"created": created, "updated": updated}

    def _update_assignment(self, employee: Employee, values: dict[str, Any],
                           ctx: ImportContext) -> None:
        current = services.current_assignment(employee)
        if current is None:
            services.change_assignment(employee, effective_from=employee.hire_date,
                                       by=ctx.user, **values)
            return
        changed = {k: v for k, v in values.items() if getattr(current, k) != v}
        if changed:
            from django.utils import timezone

            start = max(timezone.localdate(), current.effective_from)
            services.change_assignment(employee, effective_from=start, by=ctx.user, **changed)
