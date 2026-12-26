"""Templates: pay components, pay records and per-payroll inputs."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError

from apps.core.exceptions import InvalidInput
from apps.employees.models import Employee
from apps.imports.spec import Column, ImportContext, ImportSpec, register
from apps.rules.formula import FormulaError, validate

from . import engine
from .models import (
    EmployeePay,
    PayComponent,
    PayrollInput,
    PayrollLine,
    PayrollRun,
    PayVariable,
    validate_code,
)


def _split(value: str | None) -> list[str]:
    return [x.strip() for x in value.split(",") if x.strip()] if value else []


def _employee_errors(row: dict[str, Any]) -> dict[str, str]:
    if not Employee.objects.filter(employee_number=row["employee_number"]).exists():
        return {"employee_number": f"No employee with number {row['employee_number']!r}"}
    return {}


@register
class PayComponentSpec(ImportSpec):
    key = "pay_components"
    title = "Pay components"
    description = "Earnings, deductions, employer contributions and working figures."
    feature = "payroll"
    unique_columns = ("code",)

    def columns(self, ctx: ImportContext | None = None) -> list[Column]:
        return [
            Column("code", "Code", required=True, max_length=60, example="housing"),
            Column("name", "Name", required=True, max_length=120, example="Housing allowance"),
            Column("kind", "Kind", kind="choice", required=True,
                   choices=("earning", "deduction", "employer", "info"), example="earning"),
            Column("formula", "Formula", required=True, example="basic * 0.5"),
            Column("tags", "Tags", example="pensionable",
                   help="Comma-separated; tag_<name> adds up tagged lines"),
            Column("applies_to", "Only for", example="",
                   help="Comma-separated group refs, e.g. pay_group:site; empty = everyone"),
            Column("order", "Order", kind="int", example="30"),
            Column("show_on_payslip", "On payslip", kind="bool", example="yes"),
            Column("is_active", "Active", kind="bool", example="yes"),
        ]

    def validate(self, row: dict[str, Any], ctx: ImportContext) -> dict[str, str]:
        try:
            validate_code(row["code"])
        except ValidationError as exc:
            return {"code": "; ".join(exc.messages)}
        known = set(engine.catalogue()) | set(ctx.file_values("code"))  # this file's codes too
        try:
            validate(row["formula"], known)
        except FormulaError as exc:
            return {"formula": str(exc)}
        return {}

    def commit_row(self, row: dict[str, Any], ctx: ImportContext) -> bool:
        defaults = {"name": row["name"], "kind": row["kind"], "formula": row["formula"],
                    "tags": _split(row.get("tags")), "applies_to": _split(row.get("applies_to"))}
        for f in ("order", "show_on_payslip", "is_active"):
            if row.get(f) is not None:
                defaults[f] = row[f]
        _, created = PayComponent.objects.update_or_create(code=row["code"], defaults=defaults)
        return created


@register
class PayRecordSpec(ImportSpec):
    key = "pay_records"
    title = "Pay records"
    description = ("Each person's monthly salary or daily rate from a date. A later date is a "
                   "change; earlier records stay as history.")
    feature = "payroll"

    def columns(self, ctx: ImportContext | None = None) -> list[Column]:
        cols = [
            Column("employee_number", "Employee number", required=True, example="EMP-00001"),
            Column("effective_from", "From", kind="date", required=True, example="2026-01-01"),
            Column("basis", "Basis", kind="choice", required=True, choices=("monthly", "daily"),
                   example="monthly"),
            Column("amount", "Amount", kind="decimal", required=True, example="250000",
                   help="Monthly salary, or the daily rate"),
            Column("note", "Note", max_length=255, example=""),
        ]
        for v in PayVariable.objects.filter(kind="standing"):
            cols.append(Column(f"var_{v.code}", v.name, kind="decimal", example="",
                               help=v.description or "Leave empty for the default"))
        return cols

    def validate(self, row: dict[str, Any], ctx: ImportContext) -> dict[str, str]:
        errors = _employee_errors(row)
        if Decimal(row["amount"]) < 0:
            errors["amount"] = "Cannot be negative"
        return errors

    def commit_row(self, row: dict[str, Any], ctx: ImportContext) -> bool:
        values = {k[4:]: str(v) for k, v in row.items() if k.startswith("var_") and v is not None}
        _, created = EmployeePay.objects.update_or_create(
            employee=Employee.objects.get(employee_number=row["employee_number"]),
            effective_from=row["effective_from"],
            defaults={"basis": row["basis"], "amount": row["amount"], "values": values,
                      "note": row.get("note") or "", "created_by": ctx.user})
        return created


@register
class PayrollInputSpec(ImportSpec):
    key = "payroll_inputs"
    title = "Payroll inputs"
    description = "Per-payroll amounts (bonus, arrears, advances) for one month."
    feature = "payroll"

    def columns(self, ctx: ImportContext | None = None) -> list[Column]:
        codes = tuple(PayVariable.objects.filter(kind="period").values_list("code", flat=True))
        return [
            Column("employee_number", "Employee number", required=True, example="EMP-00001"),
            Column("month", "Month", required=True, example="2026-03", help="YYYY-MM"),
            Column("variable", "Variable", kind="choice", required=True, choices=codes,
                   example=codes[0] if codes else "bonus"),
            Column("amount", "Amount", kind="decimal", required=True, example="50000"),
            Column("note", "Note", max_length=255, example=""),
        ]

    @staticmethod
    def _start(value: str) -> Any:
        from datetime import date

        try:
            y, m = value.split("-")
            return date(int(y), int(m), 1)
        except (ValueError, TypeError):
            raise InvalidInput("Use YYYY-MM") from None

    def validate(self, row: dict[str, Any], ctx: ImportContext) -> dict[str, str]:
        errors = _employee_errors(row)
        try:
            start = self._start(row["month"])
        except InvalidInput:
            return {**errors, "month": "Use YYYY-MM, e.g. 2026-03"}
        if not errors and PayrollLine.objects.filter(
                employee__employee_number=row["employee_number"], run__period_start=start,
                run__status__in=PayrollRun.FROZEN).exists():
            errors["month"] = "That month's payroll is submitted or approved"
        return errors

    def commit_row(self, row: dict[str, Any], ctx: ImportContext) -> bool:
        _, created = PayrollInput.objects.update_or_create(
            employee=Employee.objects.get(employee_number=row["employee_number"]),
            period_start=self._start(row["month"]),
            variable=PayVariable.objects.get(code=row["variable"]),
            defaults={"amount": Decimal(row["amount"]), "note": row.get("note") or "",
                      "created_by": ctx.user})
        return created

