"""The bridge between WorkNexa and django-fingerprint-attendance.

``AttendanceIdentity`` is what the package's enrollees point to (its ``EMPLOYEE_MODEL``). It
mirrors the few employee fields the package needs, so the package never reads the
``employees_employee`` table. That keeps WorkNexa's strict row-level security on employee
records intact while the package's device pushes and background jobs run without a company
context. Package records are separated by company through its own owner scoping (the owner key
is the company UUID).
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db import models

from apps.core.models import TimeStampedModel
from apps.tenants import context


class IdentityManager(models.Manager):
    """Scoped to the current company when one is set (API requests); unscoped otherwise, so
    the package's device and background code can follow its foreign keys."""

    def get_queryset(self) -> models.QuerySet:
        qs = super().get_queryset()
        company_id = context.current_company_id()
        if company_id is not None and not context.is_platform():
            qs = qs.filter(company_id=company_id)
        return qs


class AttendanceIdentity(TimeStampedModel):
    company = models.ForeignKey("tenants.Company", on_delete=models.CASCADE, related_name="+")
    employee = models.OneToOneField("employees.Employee", on_delete=models.CASCADE,
                                    related_name="attendance_identity")
    employee_number = models.CharField(max_length=40)
    display_name = models.CharField(max_length=24,
                                    help_text="Name shown on devices (ZKTeco limit 24)")
    is_active = models.BooleanField(default=True)

    objects = IdentityManager()
    all_objects = models.Manager()  # noqa: DJ012

    class Meta:
        ordering = ["employee_number"]
        constraints = [models.UniqueConstraint(fields=["company", "employee_number"],
                                               name="uniq_identity_number")]

    def __str__(self) -> str:
        return f"{self.employee_number} {self.display_name}"

    def get_full_name(self) -> str:
        return self.display_name


class DeviceClaim(TimeStampedModel):
    """A company's claim on a device serial number. Only claimed devices can be approved, and a
    serial number belongs to one company at a time."""

    company = models.ForeignKey("tenants.Company", on_delete=models.CASCADE, related_name="+")
    serial_number = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=120, blank=True)
    claimed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    objects = IdentityManager()
    all_objects = models.Manager()  # noqa: DJ012

    class Meta:
        ordering = ["serial_number"]

    def __str__(self) -> str:
        return self.serial_number


def owner_key(company: Any) -> str:
    """The package's owner key for a company: its public UUID."""
    return str(company.uuid)
