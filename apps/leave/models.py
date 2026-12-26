"""Leave: each company's own leave types, entitlements, balances and requests."""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned


class LeaveType(TimeStampedModel, TenantOwned):
    """A kind of leave the company offers, with its own rules. Nothing is built in."""

    class Accrual(models.TextChoices):
        UPFRONT = "upfront", "Whole entitlement at the start of the leave year"
        MONTHLY = "monthly", "Earned month by month"

    class DayCount(models.TextChoices):
        WORKING = "working", "Working days (skips rest days and public holidays)"
        CALENDAR = "calendar", "Calendar days (e.g. maternity)"

    code = models.SlugField(max_length=40)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    entitlement_days = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
        help_text="Days per leave year. Empty means no limit (e.g. unpaid leave).")
    accrual = models.CharField(max_length=10, choices=Accrual.choices, default=Accrual.UPFRONT)
    day_count = models.CharField(max_length=10, choices=DayCount.choices,
                                 default=DayCount.WORKING)
    pay_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("100"),
        help_text="100 = full pay, 50 = half pay, 0 = unpaid. Payroll and attendance use it.")
    carry_forward_max = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal("0"),
        help_text="Unused days that move to the next leave year. Empty means all of them.",
        null=True, blank=True)
    allow_half_day = models.BooleanField(default=True)
    allow_negative = models.BooleanField(default=False,
                                         help_text="Allow taking more than the balance")
    requires_document = models.BooleanField(default=False)
    document_after_days = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("0"),
        help_text="A document is needed when the request is longer than this many days")
    min_notice_days = models.PositiveIntegerField(default=0)
    max_days_per_request = models.DecimalField(max_digits=6, decimal_places=2, null=True,
                                               blank=True)
    eligible_after_months = models.PositiveIntegerField(
        default=0, help_text="Months of service before this leave can be taken")
    eligible_genders = models.JSONField(
        default=list, blank=True, help_text='Empty = everyone; e.g. ["female"] for maternity')
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "name"]
        constraints = [models.UniqueConstraint(fields=["company", "code"],
                                               name="uniq_leave_type_code")]

    def __str__(self) -> str:
        return self.name

    @property
    def is_paid(self) -> bool:
        return self.pay_percentage > 0

    @property
    def unlimited(self) -> bool:
        return self.entitlement_days is None


class LeaveEntitlement(TimeStampedModel, TenantOwned):
    """A different entitlement for a group (grade, pay group, category...) or one employee,
    from a date. The most specific one wins, as with settings."""

    class Scope(models.TextChoices):
        GROUP = "group"
        EMPLOYEE = "employee"

    leave_type = models.ForeignKey(LeaveType, on_delete=models.CASCADE,
                                   related_name="entitlements")
    scope = models.CharField(max_length=10, choices=Scope.choices)
    scope_ref = models.CharField(max_length=120,
                                 help_text="e.g. grade:<uuid>, pay_group:monthly, or an "
                                 "employee UUID")
    days = models.DecimalField(max_digits=6, decimal_places=2)
    effective_from = models.DateField(default=timezone.localdate)

    class Meta:
        ordering = ["leave_type", "scope", "scope_ref", "-effective_from"]
        constraints = [models.UniqueConstraint(
            fields=["leave_type", "scope", "scope_ref", "effective_from"],
            name="uniq_leave_entitlement")]


class LeaveLedgerEntry(TimeStampedModel, TenantOwned):
    """Balance movements that cannot be worked out from rules and requests: opening balances
    (by template), manual adjustments. Append-only."""

    class Kind(models.TextChoices):
        OPENING = "opening", "Opening balance"
        ADJUSTMENT = "adjustment", "Adjustment"

    employee = models.ForeignKey("employees.Employee", on_delete=models.CASCADE,
                                 related_name="leave_ledger")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.CASCADE, related_name="ledger")
    leave_year = models.PositiveIntegerField(help_text="Year in which the leave year starts")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    days = models.DecimalField(max_digits=6, decimal_places=2,
                               help_text="Positive adds days, negative removes them")
    note = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "leave ledger entries"

    def save(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        if self.pk is not None:
            raise ValueError("Ledger entries are append-only; add a correcting entry")
        super().save(*args, **kwargs)


def _document_path(instance: LeaveRequest, filename: str) -> str:
    return f"leave-documents/{instance.company_id}/{instance.uuid}/{filename}"


class LeaveRequest(TimeStampedModel, TenantOwned):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"

    employee = models.ForeignKey("employees.Employee", on_delete=models.CASCADE,
                                 related_name="leave_requests")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name="requests")
    start_date = models.DateField()
    end_date = models.DateField()
    half_day = models.BooleanField(default=False, help_text="Only for one-day requests")
    days = models.DecimalField(max_digits=6, decimal_places=2)
    leave_year = models.PositiveIntegerField()
    reason = models.TextField(blank=True)
    document = models.FileField(upload_to=_document_path, blank=True, null=True)
    handover_to = models.ForeignKey("employees.Employee", null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True,
                                     on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)
    approval_request = models.ForeignKey("approvals.ApprovalRequest", null=True, blank=True,
                                         on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-start_date", "-created_at"]
        indexes = [models.Index(fields=["company", "employee", "status", "start_date"])]

    def __str__(self) -> str:
        return f"{self.leave_type} {self.start_date}..{self.end_date} ({self.status})"
