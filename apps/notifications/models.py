from django.conf import settings
from django.db import models

from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned

CHANNEL_CHOICES = [("email", "Email"), ("in_app", "In-app"), ("sms", "SMS"),
                   ("whatsapp", "WhatsApp")]


class NotificationTemplate(TimeStampedModel, TenantOwned):
    """A company's own wording for an event on one channel (overrides the default)."""

    event = models.CharField(max_length=60)
    channel = models.CharField(max_length=10, choices=CHANNEL_CHOICES)
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company", "event", "channel"],
                                               name="uniq_notification_template")]


class NotificationPreference(TimeStampedModel, TenantOwned):
    """A person's opt-out from a channel (e.g. no WhatsApp), within what the company allows."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="+")
    channel = models.CharField(max_length=10, choices=CHANNEL_CHOICES)
    enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company", "user", "channel"],
                                               name="uniq_notification_pref")]


class Notification(TimeStampedModel, TenantOwned):
    class Status(models.TextChoices):
        QUEUED = "queued"
        SENT = "sent"
        FAILED = "failed"
        SKIPPED = "skipped"

    event = models.CharField(max_length=60)
    channel = models.CharField(max_length=10, choices=CHANNEL_CHOICES)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                             on_delete=models.SET_NULL, related_name="+")
    address = models.CharField(max_length=255, blank=True, help_text="Email or phone")
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    error = models.TextField(blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["company", "user", "channel", "read_at"])]
