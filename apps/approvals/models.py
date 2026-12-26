from __future__ import annotations

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone

from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned


class ApprovalChain(TimeStampedModel, TenantOwned):
    """Who approves a type of request, in order. One per request type is active at a time.

    A small company may have one step ("Owner"); a large one four ("Supervisor, HR Manager,
    Finance Manager, MD"). Steps can apply only above or below an amount or duration.
    """

    request_type = models.CharField(max_length=60,
                                    help_text="e.g. leave, overtime, attendance_adjustment, "
                                    "payroll, bank_change, loan")
    name = models.CharField(max_length=120)
    effective_from = models.DateField(default=timezone.localdate)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["request_type", "-effective_from"]

    def __str__(self) -> str:
        return f"{self.name} ({self.request_type})"


class ApprovalStep(TimeStampedModel, TenantOwned):
    class ApproverType(models.TextChoices):
        ROLE = "role", "Anyone with a role"
        USER = "user", "A named person"
        SUPERVISOR = "supervisor", "The requester's supervisor"
        DEPARTMENT_HEAD = "department_head", "The requester's department head"

    chain = models.ForeignKey(ApprovalChain, on_delete=models.CASCADE, related_name="steps")
    order = models.PositiveIntegerField()
    name = models.CharField(max_length=120, blank=True)
    approver_type = models.CharField(max_length=20, choices=ApproverType.choices)
    role = models.ForeignKey("permissions.Role", null=True, blank=True, on_delete=models.PROTECT,
                             related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                             on_delete=models.PROTECT, related_name="+")
    min_amount = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True,
                                     help_text="Only applies when the amount is at least this")
    max_amount = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True,
                                     help_text="Only applies when the amount is at most this")

    class Meta:
        ordering = ["chain", "order"]
        constraints = [models.UniqueConstraint(fields=["chain", "order"],
                                               name="uniq_step_order")]

    def applies_to(self, amount: object) -> bool:
        if amount is None:
            return self.min_amount is None
        if self.min_amount is not None and amount < self.min_amount:  # type: ignore[operator]
            return False
        if self.max_amount is not None and amount > self.max_amount:  # type: ignore[operator]
            return False
        return True


class ApprovalRequest(TimeStampedModel, TenantOwned):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"

    request_type = models.CharField(max_length=60)
    chain = models.ForeignKey(ApprovalChain, null=True, blank=True, on_delete=models.PROTECT,
                              related_name="requests")
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.CharField(max_length=64)
    subject = GenericForeignKey("content_type", "object_id")
    title = models.CharField(max_length=200, blank=True)
    amount = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    step_orders = models.JSONField(default=list, blank=True,
                                   help_text="Orders of the steps that apply to this request")
    current_step = models.PositiveIntegerField(null=True, blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True,
                                     on_delete=models.SET_NULL, related_name="+")
    requester_employee = models.ForeignKey("employees.Employee", null=True, blank=True,
                                           on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["company", "status", "request_type"])]


class ApprovalAction(TimeStampedModel, TenantOwned):
    class Action(models.TextChoices):
        APPROVE = "approve"
        REJECT = "reject"
        CANCEL = "cancel"
        AUTO = "auto"

    request = models.ForeignKey(ApprovalRequest, on_delete=models.CASCADE,
                                related_name="actions")
    step_order = models.PositiveIntegerField(null=True, blank=True)
    action = models.CharField(max_length=10, choices=Action.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                              related_name="+")
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["created_at", "id"]
