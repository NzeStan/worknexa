"""Payroll: company-defined components, pay records, inputs, runs and frozen lines.

Nothing about pay is fixed in code. Each company defines its components as formulas (and may
override a formula for a group or one person), the variables it needs (standing ones such as
annual rent, and per-period ones such as a bonus), and each person's pay record. A payroll run
works everything out, keeps a snapshot of the formulas and figures it used, and is frozen once
approved: corrections go into a later run.
"""

from __future__ import annotations

import re
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned

CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,59}$")
RESERVED = {"gross", "total_deductions", "net", "employer_cost", "and", "or", "not", "true",
            "false", "if", "min", "max", "abs", "round", "floor", "ceil", "progressive"}


def validate_code(value: str) -> None:
    if not CODE_RE.match(value or ""):
        raise ValidationError("Use lower-case letters, digits and _ , starting with a letter")
    if value in RESERVED or value.startswith(("ytd_", "tag_")):
        raise ValidationError(f"'{value}' is reserved")


class PayComponent(TimeStampedModel, TenantOwned):
    """One line of pay: an earning, a deduction, an employer contribution, or a working figure
    (``info``) used by other formulas. Its code is the name other formulas use."""

    class Kind(models.TextChoices):
        EARNING = "earning", "Earning"
        DEDUCTION = "deduction", "Employee deduction"
        EMPLOYER = "employer", "Employer contribution"
        INFO = "info", "Working figure"

    code = models.CharField(max_length=60, validators=[validate_code])
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    formula = models.TextField(help_text="e.g. basic * 0.08")
    description = models.CharField(max_length=255, blank=True)
    tags = models.JSONField(default=list, blank=True,
                            help_text="e.g. ['pensionable']; tag_<name> sums tagged lines")
    applies_to = models.JSONField(default=list, blank=True,
                                  help_text="Group refs such as 'pay_group:site'; empty = all")
    show_on_payslip = models.BooleanField(default=True)
    show_if_zero = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    effective_from = models.DateField(null=True, blank=True)
    effective_to = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["order", "code"]
        constraints = [models.UniqueConstraint(fields=["company", "code"],
                                               name="uniq_pay_component_code")]

    def __str__(self) -> str:
        return f"{self.code} ({self.kind})"

    @property
    def is_money(self) -> bool:
        return self.kind != self.Kind.INFO


class PayComponentRule(TimeStampedModel, TenantOwned):
    """A different formula for a group or one employee, from a date."""

    class Scope(models.TextChoices):
        GROUP = "group", "Group"
        EMPLOYEE = "employee", "Employee"

    component = models.ForeignKey(PayComponent, on_delete=models.CASCADE, related_name="rules")
    scope = models.CharField(max_length=10, choices=Scope.choices)
    scope_ref = models.CharField(max_length=80)
    formula = models.TextField()
    effective_from = models.DateField()

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["component", "scope", "scope_ref", "effective_from"],
            name="uniq_pay_component_rule")]


class PayVariable(TimeStampedModel, TenantOwned):
    """A named value formulas can use. ``standing`` values sit on the pay record (e.g. annual
    rent); ``period`` values are entered for one payroll (e.g. bonus, salary advance)."""

    class Kind(models.TextChoices):
        STANDING = "standing", "On the pay record"
        PERIOD = "period", "Per payroll"

    code = models.CharField(max_length=60, validators=[validate_code])
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    default = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0"))
    description = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["company", "code"],
                                               name="uniq_pay_variable_code")]


class EmployeePay(TimeStampedModel, TenantOwned):
    """Someone's pay from a date: a monthly salary or a daily rate, plus standing values."""

    class Basis(models.TextChoices):
        MONTHLY = "monthly", "Monthly salary"
        DAILY = "daily", "Daily rate"

    employee = models.ForeignKey("employees.Employee", on_delete=models.CASCADE,
                                 related_name="pay_records")
    effective_from = models.DateField()
    basis = models.CharField(max_length=10, choices=Basis.choices)
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    values = models.JSONField(default=dict, blank=True)
    note = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["employee_id", "-effective_from"]
        constraints = [models.UniqueConstraint(fields=["employee", "effective_from"],
                                               name="uniq_employee_pay_date")]


class PayrollRun(TimeStampedModel, TenantOwned):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        CALCULATED = "calculated", "Calculated"
        SUBMITTED = "submitted", "Waiting for approval"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        PAID = "paid", "Paid"
        CANCELLED = "cancelled", "Cancelled"

    FROZEN = (Status.SUBMITTED, Status.APPROVED, Status.PAID)
    FINAL = (Status.APPROVED, Status.PAID)

    name = models.CharField(max_length=120)
    period_start = models.DateField()
    period_end = models.DateField()
    pay_date = models.DateField()
    pay_group = models.CharField(max_length=60, blank=True,
                                 help_text="Only this pay group; empty = everyone")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    snapshot = models.JSONField(default=dict, blank=True)
    totals = models.JSONField(default=dict, blank=True)
    warnings = models.JSONField(default=list, blank=True)
    calculated_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    note = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    approval_request = models.ForeignKey("approvals.ApprovalRequest", null=True, blank=True,
                                         on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-period_start", "-created_at"]

    def __str__(self) -> str:
        return self.name

    @property
    def is_frozen(self) -> bool:
        return self.status in self.FROZEN


class PayrollInput(TimeStampedModel, TenantOwned):
    """A per-period value (bonus, advance, arrears) for one person in one month."""

    employee = models.ForeignKey("employees.Employee", on_delete=models.CASCADE,
                                 related_name="payroll_inputs")
    period_start = models.DateField(help_text="First day of the month")
    variable = models.ForeignKey(PayVariable, on_delete=models.PROTECT, related_name="inputs")
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    note = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["employee", "period_start", "variable"],
                                               name="uniq_payroll_input")]


class FrozenRunError(Exception):
    pass


class PayrollLine(TimeStampedModel, TenantOwned):
    """One person in one run: every input, every worked-out value, and the payslip lines."""

    class Status(models.TextChoices):
        OK = "ok", "OK"
        ERROR = "error", "Needs attention"
        EXCLUDED = "excluded", "Excluded"

    run = models.ForeignKey(PayrollRun, on_delete=models.CASCADE, related_name="lines")
    employee = models.ForeignKey("employees.Employee", on_delete=models.PROTECT,
                                 related_name="payroll_lines")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OK)
    error = models.TextField(blank=True)
    inputs = models.JSONField(default=dict)
    values = models.JSONField(default=dict)
    items = models.JSONField(default=list)
    gross = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0"))
    total_deductions = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0"))
    net = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0"))
    employer_cost = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0"))
    payslip_number = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["employee__employee_number"]
        constraints = [models.UniqueConstraint(fields=["run", "employee"],
                                               name="uniq_payroll_line")]

    def save(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        if self.pk and PayrollRun.all_objects.filter(
                pk=self.run_id, status__in=PayrollRun.FINAL).exists() \
                and set(kwargs.get("update_fields") or ()) != {"payslip_number", "updated_at"}:
            raise FrozenRunError("This payroll is approved; it cannot change")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        if PayrollRun.all_objects.filter(pk=self.run_id, status__in=PayrollRun.FROZEN).exists():
            raise FrozenRunError("This payroll is frozen; it cannot change")
        return super().delete(*args, **kwargs)
