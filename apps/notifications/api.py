from __future__ import annotations

from typing import Any

from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from apps.core.api import CompanyAPIView, CompanyGenericViewSet, CompanyViewSet

from .models import CHANNEL_CHOICES, Notification, NotificationPreference, NotificationTemplate
from .registry import events
from .services import render


class EventSerializer(serializers.Serializer):
    key = serializers.CharField()
    label = serializers.CharField()
    variables = serializers.ListField(child=serializers.CharField())
    defaults = serializers.DictField()


class EventListView(CompanyAPIView):
    serializer_class = EventSerializer
    permission_map = {"get": "notifications.manage"}

    def get(self, request: Request) -> Response:
        return Response([{"key": e.key, "label": e.label, "variables": list(e.variables),
                          "defaults": {"subject": e.subject, "body": e.body, "short": e.short}}
                         for e in events])


class TemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationTemplate
        fields = ["uuid", "event", "channel", "subject", "body"]
        read_only_fields = ["uuid"]

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs.get("event") and attrs["event"] not in events:
            raise serializers.ValidationError({"event": "Unknown event"})
        for field in ("subject", "body"):
            if field in attrs:
                try:
                    render(attrs[field], {})
                except (ValueError, IndexError) as exc:
                    raise serializers.ValidationError({field: str(exc)}) from None
        return attrs


class TemplateViewSet(CompanyViewSet):
    serializer_class = TemplateSerializer
    permission_map = {a: "notifications.manage" for a in
                      ("list", "retrieve", "create", "partial_update", "destroy")}

    def get_queryset(self) -> Any:
        return NotificationTemplate.objects.all()


class InboxSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ["uuid", "event", "subject", "body", "read_at", "created_at"]


class InboxViewSet(CompanyGenericViewSet):
    """The signed-in person's in-app notifications."""

    serializer_class = InboxSerializer
    permission_map: dict[str, Any] = {"list": None, "retrieve": None, "read": None}

    def get_queryset(self) -> Any:
        if getattr(self, "swagger_fake_view", False):
            return Notification.objects.none()
        qs = Notification.objects.filter(user=self.request.user, channel="in_app")
        if self.request.query_params.get("unread") == "true":
            qs = qs.filter(read_at__isnull=True)
        return qs

    @action(detail=True, methods=["post"])
    def read(self, request: Request, uuid: str | None = None) -> Response:
        n = self.get_object()
        if n.read_at is None:
            n.read_at = timezone.now()
            n.save(update_fields=["read_at", "updated_at"])
        return Response(InboxSerializer(n).data)


class PreferenceSerializer(serializers.Serializer):
    email = serializers.BooleanField(required=False)
    in_app = serializers.BooleanField(required=False)
    sms = serializers.BooleanField(required=False)
    whatsapp = serializers.BooleanField(required=False)


class PreferenceView(CompanyAPIView):
    """Your own channel opt-outs, within the channels your company has switched on."""

    serializer_class = PreferenceSerializer

    permission_map: dict[str, Any] = {"get": None, "put": None}

    def get(self, request: Request) -> Response:
        off = set(NotificationPreference.objects.filter(user=request.user, enabled=False)
                  .values_list("channel", flat=True))
        return Response({c: c not in off for c, _ in CHANNEL_CHOICES})

    def put(self, request: Request) -> Response:
        valid = {c for c, _ in CHANNEL_CHOICES}
        for channel, enabled in request.data.items():
            if channel not in valid or not isinstance(enabled, bool):
                return Response({"error": {"code": "invalid_input",
                                           "message": f"Bad preference {channel!r}",
                                           "details": {}}}, status=400)
            NotificationPreference.objects.update_or_create(
                user=request.user, channel=channel, defaults={"enabled": enabled})
        return self.get(request)
