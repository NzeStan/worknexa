from django.conf import settings
from django.db import models

from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned


class ImportBatch(TimeStampedModel, TenantOwned):
    class Status(models.TextChoices):
        PREVIEW = "preview", "Awaiting confirmation"
        COMMITTED = "committed", "Saved"
        DISCARDED = "discarded", "Discarded"
        FAILED = "failed", "Failed"

    spec_key = models.CharField(max_length=60)
    spec_version = models.PositiveIntegerField()
    filename = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PREVIEW)
    total_rows = models.PositiveIntegerField(default=0)
    accepted = models.JSONField(default=list, blank=True)  # [{"row": 3, "data": {...}}]
    rejected = models.JSONField(default=list, blank=True)  # [{"row": 4, "data": {}, "errors": {}}]
    result = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    committed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+")
    committed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "import batches"
