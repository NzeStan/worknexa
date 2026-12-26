"""Each company's own structure. Nothing here is assumed: companies define it all."""

from __future__ import annotations

from django.db import models

from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned


class _Coded(TimeStampedModel, TenantOwned):
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=40)
    is_active = models.BooleanField(default=True)

    class Meta:
        abstract = True
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.code})"


class Department(_Coded):
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT,
                               related_name="children")
    head = models.ForeignKey("employees.Employee", null=True, blank=True,
                             on_delete=models.SET_NULL, related_name="+")

    class Meta(_Coded.Meta):
        constraints = [models.UniqueConstraint(fields=["company", "code"],
                                               name="uniq_department_code")]


class Location(_Coded):
    address = models.TextField(blank=True)
    state = models.CharField(max_length=60, blank=True,
                             help_text="Nigerian state, used for PAYE remittance")
    timezone = models.CharField(max_length=64, blank=True,
                                help_text="Leave empty to use the company time zone")

    class Meta(_Coded.Meta):
        constraints = [models.UniqueConstraint(fields=["company", "code"],
                                               name="uniq_location_code")]


class Designation(_Coded):
    class Meta(_Coded.Meta):
        constraints = [models.UniqueConstraint(fields=["company", "code"],
                                               name="uniq_designation_code")]


class Grade(_Coded):
    level = models.PositiveIntegerField(default=0)

    class Meta(_Coded.Meta):
        ordering = ["level", "name"]
        constraints = [models.UniqueConstraint(fields=["company", "code"],
                                               name="uniq_grade_code")]


class EmploymentCategory(_Coded):
    """E.g. permanent, contract, casual, daily-paid. Fully company-defined."""

    class Meta(_Coded.Meta):
        verbose_name_plural = "employment categories"
        constraints = [models.UniqueConstraint(fields=["company", "code"],
                                               name="uniq_category_code")]
