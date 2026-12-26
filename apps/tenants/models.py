from __future__ import annotations

from typing import Any

from django.db import models
from django.utils.text import slugify

from apps.core.exceptions import InvalidInput
from apps.core.models import TimeStampedModel

from . import context
from .managers import TenantManager


class Company(TimeStampedModel):
    """A customer organisation. Everything it owns hangs off this row."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending activation"
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=80, unique=True)
    legal_name = models.CharField(max_length=255, blank=True)
    rc_number = models.CharField("CAC RC number", max_length=50, blank=True)
    industry = models.CharField(max_length=100, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)
    country = models.CharField(max_length=2, default="NG")
    timezone = models.CharField(max_length=64, default="Africa/Lagos")
    payroll_currency = models.CharField(max_length=3, default="NGN")
    logo = models.FileField(upload_to="company-logos/", blank=True, null=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    plan = models.ForeignKey("features.Plan", null=True, blank=True, on_delete=models.PROTECT,
                             related_name="companies")
    setting_template = models.ForeignKey(
        "configuration.SettingTemplate", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="companies",
        help_text="Optional industry template whose setting values sit between platform "
        "defaults and this company's own values.",
    )

    class Meta:
        verbose_name_plural = "companies"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self.slug:
            base = slugify(self.name)[:70] or "company"
            slug, n = base, 1
            while Company.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                n += 1
                slug = f"{base}-{n}"
            self.slug = slug
        super().save(*args, **kwargs)


class TenantOwned(models.Model):
    """Abstract base for every company-owned table.

    * ``objects`` is scoped to the current company and fails closed without one.
    * ``company`` is filled from the context on create and can never change afterwards.
    * Row-level security is applied to the table on PostgreSQL (see ``rls.py``).
    """

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="+",
                                editable=False)

    objects = TenantManager()
    all_objects = models.Manager()  # noqa: DJ012

    class Meta:
        abstract = True

    def save(self, *args: Any, **kwargs: Any) -> None:
        current = context.current_company_id()
        if self.company_id is None:
            self.company_id = context.require_company_id()
        elif current is not None and self.company_id != current:
            raise InvalidInput("Records cannot be written for another company",
                               code="company_mismatch")
        if self.pk is not None and not kwargs.get("force_insert"):
            stored = type(self).all_objects.filter(pk=self.pk).values_list(
                "company_id", flat=True).first()
            if stored is not None and stored != self.company_id:
                raise InvalidInput("A record cannot move to another company",
                                   code="company_mismatch")
        super().save(*args, **kwargs)
