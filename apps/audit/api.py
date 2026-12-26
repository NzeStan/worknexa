from typing import Any

from rest_framework import serializers

from apps.core.api import CompanyGenericViewSet

from .models import AuditLog


class AuditSerializer(serializers.ModelSerializer):
    actor = serializers.EmailField(source="actor.email", default=None, read_only=True)

    class Meta:
        model = AuditLog
        fields = ["at", "actor", "action", "target_type", "target_id", "changes"]


class AuditViewSet(CompanyGenericViewSet):
    serializer_class = AuditSerializer
    permission_map = {"list": "audit.view", "retrieve": "audit.view"}
    filterset_fields = ["action", "target_type", "target_id"]
    lookup_field = "pk"

    def get_queryset(self) -> Any:
        return AuditLog.objects.select_related("actor")
