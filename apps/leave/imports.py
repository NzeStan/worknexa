"""Templates: leave types and opening balances."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from apps.employees.models import Employee
from apps.imports.spec import Column, ImportContext, ImportSpec, register

from . import services
from .models import LeaveLedgerEntry, LeaveType


@register
class LeaveTypeSpec(ImportSpec):
    key = "leave_types"
    title = "Leave types"
    description = ("Your company's leave types and their rules. Re-uploading a code updates "
                   "that type.")
    feature = "leave"
    unique_columns = ("code",)

    def columns(self, ctx: ImportContext | None = None) -> list[Column]:
        return [
            Column("code", "Code", required=True, max_length=40, example="annual"),
            Column("name", "Name", required=True, max_length=100, example="Annual leave"),
            Column("entitlement_days", "Days per year", kind="decimal", example="15",
                   help="Leave empty for no limit (e.g. unpaid leave)"),
            Column("accrual", "Accrual", kind="choice", choices=("upfront", "monthly"),
                   example="upfront"),
            Column("day_count", "Count", kind="choice", choices=("working", "calendar"),
                   example="working"),
            Column("pay_percentage", "Pay %", kind="decimal", example="100",
                   help="100 full pay, 50 half pay, 0 unpaid"),
            Column("carry_forward_max", "Carry forward (days)", kind="decimal", example="5",
                   help="0 = none; leave empty to carry everything"),
            Column("requires_document", "Needs a document", kind="bool", example="no"),
            Column("document_after_days", "Document after (days)", kind="decimal",
                   example="0"),
            Column("min_notice_days", "Notice (days)", kind="int", example="7"),
            Column("allow_half_day", "Half days allowed", kind="bool", example="yes"),
            Column("eligible_genders", "Only for", example="",
                   help="Comma-separated, e.g. female; empty = everyone"),
        ]

    def validate(self, row: dict[str, Any], ctx: ImportContext) -> dict[str, str]:
        pay = row.get("pay_percentage")
        if pay is not None and not Decimal("0") <= Decimal(pay) <= Decimal("100"):
            return {"pay_percentage": "Pay % must be between 0 and 100"}
        return {}

    def commit_row(self, row: dict[str, Any], ctx: ImportContext) -> bool:
        defaults: dict[str, Any] = {"name": row["name"],
                                    "entitlement_days": row.get("entitlement_days")}
        for field in ("accrual", "day_count", "pay_percentage", "document_after_days",
                      "min_notice_days", "requires_document", "allow_half_day"):
            if row.get(field) is not None:
                defaults[field] = row[field]
        if "carry_forward_max" in row:
            defaults["carry_forward_max"] = row.get("carry_forward_max")
        genders = row.get("eligible_genders")
        defaults["eligible_genders"] = [g.strip().lower() for g in genders.split(",")
                                        if g.strip()] if genders else []
        _, created = LeaveType.objects.update_or_create(code=row["code"], defaults=defaults)
        return created


@register
class LeaveBalanceSpec(ImportSpec):
    key = "leave_balances"
    title = "Leave opening balances"
    description = ("Balances brought in from your old system, or corrections. Each row adds "
                   "days (use a negative number to remove days) to one person's leave year.")
    feature = "leave"

    def columns(self, ctx: ImportContext | None = None) -> list[Column]:
        return [
            Column("employee_number", "Employee number", required=True, example="EMP-00001"),
            Column("leave_type", "Leave type code", required=True, example="annual"),
            Column("leave_year", "Leave year", kind="int", example="2026",
                   help="Year the leave year starts in; empty = the current leave year"),
            Column("days", "Days", kind="decimal", required=True, example="4.5"),
            Column("kind", "Kind", kind="choice", choices=("opening", "adjustment"),
                   example="opening"),
            Column("note", "Note", required=True, max_length=255,
                   example="Balance from previous system"),
        ]

    def validate(self, row: dict[str, Any], ctx: ImportContext) -> dict[str, str]:
        errors = {}
        if not Employee.objects.filter(employee_number=row["employee_number"]).exists():
            errors["employee_number"] = f"No employee with number {row['employee_number']!r}"
        if not LeaveType.objects.filter(code=row["leave_type"]).exists():
            errors["leave_type"] = f"No leave type with code {row['leave_type']!r}"
        return errors

    def commit_row(self, row: dict[str, Any], ctx: ImportContext) -> bool:
        services.adjust_balance(
            Employee.objects.get(employee_number=row["employee_number"]),
            LeaveType.objects.get(code=row["leave_type"]), Decimal(row["days"]),
            by=ctx.user, note=row["note"], leave_year=row.get("leave_year"),
            kind=row.get("kind") or LeaveLedgerEntry.Kind.OPENING)
        return True
