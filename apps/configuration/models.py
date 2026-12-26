from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned


class PlatformSettingValue(TimeStampedModel):
    """Platform-wide override of a code default (e.g. a new statutory figure), dated."""

    key = models.CharField(max_length=120)
    value = models.JSONField(null=True)
    effective_from = models.DateField(default=timezone.localdate)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["key", "effective_from"],
                                               name="uniq_platform_setting_date")]
        ordering = ["key", "-effective_from"]


class SettingTemplate(TimeStampedModel):
    """An industry starting point (e.g. 'Construction contractor'), shared by companies."""

    code = models.SlugField(max_length=60, unique=True)
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)

    def __str__(self) -> str:
        return self.name


class SettingTemplateValue(TimeStampedModel):
    template = models.ForeignKey(SettingTemplate, on_delete=models.CASCADE, related_name="values")
    key = models.CharField(max_length=120)
    value = models.JSONField(null=True)
    effective_from = models.DateField(default=timezone.localdate)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["template", "key", "effective_from"],
                                               name="uniq_template_setting_date")]


class SettingValue(TimeStampedModel, TenantOwned):
    """A company's dated value for a setting at one scope.

    ``scope_ref`` is empty for the company scope, a group reference such as
    ``pay_group:daily`` or ``department:<uuid>`` for groups, or an employee UUID.
    """

    class Scope(models.TextChoices):
        COMPANY = "company"
        GROUP = "group"
        EMPLOYEE = "employee"

    key = models.CharField(max_length=120)
    scope = models.CharField(max_length=10, choices=Scope.choices, default=Scope.COMPANY)
    scope_ref = models.CharField(max_length=120, blank=True, default="")
    value = models.JSONField(null=True)
    effective_from = models.DateField(default=timezone.localdate)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["key", "scope", "scope_ref", "-effective_from"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "key", "scope", "scope_ref", "effective_from"],
                name="uniq_setting_value_version")
        ]
        indexes = [models.Index(fields=["company", "key", "scope", "scope_ref"])]

    def __str__(self) -> str:
        ref = f"[{self.scope_ref}]" if self.scope_ref else ""
        return f"{self.key}@{self.scope}{ref} from {self.effective_from}"
