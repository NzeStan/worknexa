from __future__ import annotations

from typing import Any

from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response

from apps.core.api import CompanyGenericViewSet, actor

from . import services
from .models import DeviceClaim


class DeviceClaimSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeviceClaim
        fields = ["uuid", "serial_number", "label", "created_at"]
        read_only_fields = ["uuid", "created_at"]


class DeviceClaimViewSet(CompanyGenericViewSet):
    """Register the serial numbers of your fingerprint devices. A device that connects is only
    accepted (and can only be approved) once its serial number is registered here."""

    serializer_class = DeviceClaimSerializer
    feature_required = "attendance.fingerprint"
    permission_map = {"list": "attendance.view", "retrieve": "attendance.view",
                      "create": "attendance.devices", "destroy": "attendance.devices"}
    http_method_names = ["get", "post", "delete", "head", "options"]

    def get_queryset(self) -> Any:
        return DeviceClaim.objects.all()

    def create(self, request: Request) -> Response:
        s = DeviceClaimSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        claim = services.claim_device(s.validated_data["serial_number"],
                                      company=request.company,
                                      label=s.validated_data.get("label", ""),
                                      by=actor(request))
        return Response(DeviceClaimSerializer(claim).data, status=status.HTTP_201_CREATED)

    def destroy(self, request: Request, uuid: str | None = None) -> Response:
        services.release_device(self.get_object(), by=actor(request))
        return Response(status=status.HTTP_204_NO_CONTENT)
