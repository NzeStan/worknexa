from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned


class Plan(TimeStampedModel):
    """A subscription plan: which optional features a company may switch on."""

    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    price_per_employee = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    monthly_minimum = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, default="NGN")
    max_employees = models.PositiveIntegerField(null=True, blank=True,
                                                help_text="Empty means no limit")
    included_features = models.JSONField(
        default=list, blank=True,
        help_text='Feature keys the plan allows; ["*"] allows every feature.')
    is_public = models.BooleanField(default=True)

    class Meta:
        ordering = ["price_per_employee"]

    def __str__(self) -> str:
        return self.name

    def allows(self, key: str) -> bool:
        return "*" in self.included_features or key in self.included_features


class CompanyFeature(TimeStampedModel, TenantOwned):
    """One dated decision by a company to switch a feature on or off.

    Rows are never edited once their date has passed: a change is a new row with a new
    effective date, so the history of what was on when stays intact.
    """

    key = models.CharField(max_length=80)
    enabled = models.BooleanField()
    effective_from = models.DateField(default=timezone.localdate)
    config = models.JSONField(default=dict, blank=True,
                              help_text="Feature-specific options, e.g. an SMS sender name")
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["key", "-effective_from", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["company", "key", "effective_from"],
                                    name="uniq_company_feature_date")
        ]
        indexes = [models.Index(fields=["company", "key", "effective_from"])]

    def __str__(self) -> str:
        return f"{self.key}={'on' if self.enabled else 'off'} from {self.effective_from}"
