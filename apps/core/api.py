"""Base classes for company-scoped API endpoints."""

from __future__ import annotations

from typing import Any

from rest_framework import mixins, viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.permissions.drf import CompanyPermission, FeatureEnabled
from apps.tenants.api import CompanyScopedMixin

COMPANY_PERMISSIONS = [IsAuthenticated, FeatureEnabled, CompanyPermission]


class CompanyAPIView(CompanyScopedMixin, APIView):
    permission_classes = COMPANY_PERMISSIONS


class CompanyViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
    """CRUD for a company-owned model. Querysets are already scoped by the tenant manager."""

    permission_classes = COMPANY_PERMISSIONS
    lookup_field = "uuid"
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def perform_create(self, serializer: Any) -> None:
        serializer.save()


class CompanyReadOnlyViewSet(CompanyScopedMixin, viewsets.ReadOnlyModelViewSet):
    permission_classes = COMPANY_PERMISSIONS
    lookup_field = "uuid"


class CompanyGenericViewSet(CompanyScopedMixin, mixins.ListModelMixin,
                            mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    permission_classes = COMPANY_PERMISSIONS
    lookup_field = "uuid"


def actor(request: Any) -> Any:
    return request.user if request.user and request.user.is_authenticated else None
