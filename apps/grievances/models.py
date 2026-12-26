"""Confidential grievances.

* Text is encrypted at rest.
* An anonymous grievance stores no link to the person who raised it, anywhere (not even in the
  audit log). They follow it with a private access key shown once, kept only as a hash.
* Only the handlers named on its category see a grievance (everyone with
  ``grievances.handle`` if the category names nobody), and never the person it is about.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from apps.core.crypto import EncryptedTextField
from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned


class GrievanceCategory(TimeStampedModel, TenantOwned):
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=255, blank=True)
    handler_roles = models.ManyToManyField("permissions.Role", blank=True, related_name="+")
    handler_users = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True,
                                           related_name="+")
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "name"]
        constraints = [models.UniqueConstraint(fields=["company", "name"],
                                               name="uniq_grievance_category")]

    def __str__(self) -> str:
        return self.name


class Grievance(TimeStampedModel, TenantOwned):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        IN_REVIEW = "in_review", "In review"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"
        WITHDRAWN = "withdrawn", "Withdrawn"

    class Priority(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    ACTIVE = (Status.OPEN, Status.IN_REVIEW)

    case_number = models.CharField(max_length=20)
    category = models.ForeignKey(GrievanceCategory, on_delete=models.PROTECT,
                                 related_name="grievances")
    subject = EncryptedTextField()
    description = EncryptedTextField()
    anonymous = models.BooleanField(default=False)
    reporter = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="+",
                                 help_text="Always empty for anonymous grievances")
    access_key_hash = models.CharField(max_length=64, blank=True)
    about_employee = models.ForeignKey("employees.Employee", null=True, blank=True,
                                       on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    priority = models.CharField(max_length=6, choices=Priority.choices, default=Priority.NORMAL)
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="+")
    due_on = models.DateField()
    resolution = EncryptedTextField(blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["company", "case_number"],
                                               name="uniq_grievance_case")]

    def __str__(self) -> str:
        return self.case_number


class GrievanceMessage(TimeStampedModel, TenantOwned):
    grievance = models.ForeignKey(Grievance, on_delete=models.CASCADE, related_name="messages")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                               on_delete=models.SET_NULL, related_name="+",
                               help_text="Empty for an anonymous reporter")
    from_reporter = models.BooleanField(default=False)
    internal = models.BooleanField(default=False, help_text="Handlers only")
    body = EncryptedTextField()

    class Meta:
        ordering = ["created_at", "id"]
