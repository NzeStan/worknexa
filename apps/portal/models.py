"""Employee self-service: requests to change one's own details or salary bank account."""

from __future__ import annotations

from django.conf import settings
from django.db import models

from apps.core.crypto import EncryptedTextField
from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned


class ChangeRequest(TimeStampedModel, TenantOwned):
    class Kind(models.TextChoices):
        PROFILE = "profile", "Personal details"
        BANK = "bank", "Salary bank account"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"

    employee = models.ForeignKey("employees.Employee", on_delete=models.CASCADE,
                                 related_name="change_requests")
    kind = models.CharField(max_length=8, choices=Kind.choices)
    changes = models.JSONField(default=dict, blank=True,
                               help_text="Profile: {field: new value}")
    previous = models.JSONField(default=dict, blank=True)
    bank_details = EncryptedTextField(blank=True, help_text="New bank details (encrypted JSON)")
    reason = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True,
                                     on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=255, blank=True)
    approval_request = models.ForeignKey("approvals.ApprovalRequest", null=True, blank=True,
                                         on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]
