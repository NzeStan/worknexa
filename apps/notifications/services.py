"""Sending notifications only through the channels each company has chosen."""

from __future__ import annotations

import string
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.configuration import services as config
from apps.features import services as features
from apps.tenants import context

from .models import Notification, NotificationPreference, NotificationTemplate
from .registry import events


@dataclass
class Recipient:
    user: Any = None
    email: str = ""
    phone: str = ""
    groups: tuple[str, ...] = ()

    @classmethod
    def for_employee(cls, employee: Any) -> Recipient:
        from apps.employees.services import current_assignment

        a = current_assignment(employee)
        return cls(user=employee.user, email=employee.email or (
            employee.user.email if employee.user else ""), phone=employee.phone,
            groups=tuple(a.groups()) if a else ())


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render(text: str, values: dict[str, Any]) -> str:
    """Format with {placeholders}; unknown placeholders stay as written, no attribute access."""
    fields = [f for _, f, _, _ in string.Formatter().parse(text) if f]
    if any(("." in f or "[" in f) for f in fields):
        raise ValueError("Templates may only use plain {placeholders}")
    return text.format_map(_SafeDict({k: str(v) for k, v in values.items()}))


def channels_for(event: str, recipient: Recipient | None = None) -> list[str]:
    """Channels the company uses for this event that are switched on, minus opt-outs."""
    groups = recipient.groups if recipient else ()
    chosen = config.resolve(f"notifications.channels.{event}", groups=groups)
    result = [c for c in chosen if features.is_enabled(f"notifications.{c}")]
    if recipient and recipient.user is not None:
        off = set(NotificationPreference.objects.filter(user=recipient.user, enabled=False)
                  .values_list("channel", flat=True))
        result = [c for c in result if c not in off]
    return result


def _wording(event: str, channel: str) -> tuple[str, str]:
    d = events.get(event)
    custom = NotificationTemplate.objects.filter(event=event, channel=channel).first()
    if custom:
        return custom.subject, custom.body
    if channel in ("sms", "whatsapp"):
        return "", d.short
    return d.subject, d.body


def _address(channel: str, recipient: Recipient) -> str:
    if channel == "email":
        return recipient.email
    if channel in ("sms", "whatsapp"):
        return recipient.phone
    return ""


def notify(event: str, recipients: list[Recipient], values: dict[str, Any]) -> list[Notification]:
    """Queue messages for each recipient on each chosen channel. Never raises on delivery."""
    context.require_company_id()
    events.get(event)
    created = []
    for r in recipients:
        for channel in channels_for(event, r):
            address = _address(channel, r)
            if channel != "in_app" and not address:
                continue
            if channel == "in_app" and r.user is None:
                continue
            subject, body = _wording(event, channel)
            n = Notification.objects.create(
                event=event, channel=channel, user=r.user, address=address,
                subject=render(subject, values)[:200], body=render(body, values))
            created.append(n)
            transaction.on_commit(lambda pk=n.pk, cid=n.company_id: _enqueue(pk, cid))
    return created


def _enqueue(notification_id: int, company_id: int) -> None:
    from .tasks import deliver

    deliver.delay(notification_id, company_id)


def deliver_now(notification: Notification) -> None:
    from .backends import get_backend

    if notification.status != Notification.Status.QUEUED:
        return
    try:
        get_backend(notification.channel).send(notification)
    except Exception as exc:  # provider failure: record it, never crash the caller
        notification.status, notification.error = Notification.Status.FAILED, str(exc)[:2000]
    else:
        notification.status, notification.sent_at = Notification.Status.SENT, timezone.now()
    notification.save(update_fields=["status", "error", "sent_at", "updated_at"])
