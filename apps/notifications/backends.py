"""Delivery backends. Real SMS/WhatsApp providers plug in by setting SMS_BACKEND /
WHATSAPP_BACKEND to a class with a ``send(notification)`` method."""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from typing import Any

from django.conf import settings
from django.core.mail import send_mail
from django.utils.module_loading import import_string

logger = logging.getLogger("worknexa.notifications")


class BaseBackend:
    def send(self, notification: Any) -> None:
        raise NotImplementedError


class ConsoleBackend(BaseBackend):
    def send(self, notification: Any) -> None:
        logger.info("[%s] to %s: %s", notification.channel, notification.address,
                    notification.body)


class MemoryBackend(BaseBackend):
    """Keeps messages in memory (tests)."""

    outbox: list[Any] = []

    def send(self, notification: Any) -> None:
        MemoryBackend.outbox.append(notification)


class EmailBackend(BaseBackend):
    def send(self, notification: Any) -> None:
        send_mail(notification.subject, notification.body, settings.DEFAULT_FROM_EMAIL,
                  [notification.address])


class InAppBackend(BaseBackend):
    """In-app notifications are the stored row itself; nothing to deliver."""

    def send(self, notification: Any) -> None:
        return None


def nigerian_msisdn(phone: str) -> str:
    """08031234567 / +2348031234567 / 2348031234567 -> 2348031234567."""
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("0") and len(digits) == 11:
        digits = "234" + digits[1:]
    if not (digits.startswith("234") and len(digits) == 13):
        raise ValueError(f"Not a Nigerian mobile number: {phone!r}")
    return digits


class TermiiBackend(BaseBackend):
    """Termii (termii.com): one POST to /api/sms/send. Payslip and other HR alerts are
    transactional, so SMS goes on the ``dnd`` route; WhatsApp uses the ``whatsapp`` route.
    The sender ID is the company's ``notifications.sms_sender_name`` (registered with Termii),
    or ``TERMII_SENDER_ID``."""

    route = "dnd"
    #: tests replace this; it takes (url, json bytes) and returns (status, body bytes)
    transport = None

    def send(self, notification: Any) -> None:
        from apps.configuration import services as config

        key = getattr(settings, "TERMII_API_KEY", "")
        if not key:
            raise RuntimeError("TERMII_API_KEY is not set")
        sender = getattr(settings, "TERMII_SENDER_ID", "") or "WorkNexa"
        try:
            sender = str(config.resolve("notifications.sms_sender_name",
                                        company=notification.company_id)) or sender
        except Exception:  # noqa: BLE001  setting unavailable: keep the platform sender
            pass
        payload = json.dumps({"api_key": key, "to": nigerian_msisdn(notification.address),
                              "from": sender[:11], "sms": notification.body, "type": "plain",
                              "channel": self.route}).encode()
        url = getattr(settings, "TERMII_BASE_URL", "https://api.ng.termii.com").rstrip("/") + \
            "/api/sms/send"
        status, body = (self.transport or _post)(url, payload)
        if status >= 400:
            raise RuntimeError(f"Termii answered {status}: {body[:300]!r}")


class TermiiWhatsAppBackend(TermiiBackend):
    route = "whatsapp"


def _post(url: str, payload: bytes) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=payload, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def get_backend(channel: str) -> BaseBackend:
    return import_string(settings.NOTIFICATION_BACKENDS[channel])()
