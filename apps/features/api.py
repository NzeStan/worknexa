from __future__ import annotations

from typing import Any

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.api import CompanyAPIView, actor

from . import services
from .models import Plan
from .registry import features


def _state_json(s: services.FeatureState) -> dict[str, Any]:
    d = s.definition
    return {"key": d.key, "name": d.name, "description": d.description, "category": d.category,
            "core": d.core, "requires": list(d.requires), "enabled": s.enabled,
            "in_plan": s.in_plan, "available": d.available,
            "effective_from": s.effective_from, "config": s.config,
            "scheduled": s.scheduled}


class FeatureStateSerializer(serializers.Serializer):
    key = serializers.CharField()
    name = serializers.CharField()
    description = serializers.CharField()
    category = serializers.CharField()
    core = serializers.BooleanField()
    requires = serializers.ListField(child=serializers.CharField())
    enabled = serializers.BooleanField()
    in_plan = serializers.BooleanField()
    available = serializers.BooleanField(help_text="False until the platform offers it")
    effective_from = serializers.DateField(allow_null=True)
    config = serializers.DictField()
    scheduled = serializers.ListField(child=serializers.DictField())


class FeatureListView(CompanyAPIView):
    """Every feature with its state for the company. Nothing but core features is compulsory."""

    serializer_class = FeatureStateSerializer

    permission_map = {"get": "company.view"}

    @extend_schema(operation_id="features_list", responses=FeatureStateSerializer(many=True))
    def get(self, request: Request) -> Response:
        return Response([_state_json(s) for s in services.state(request.company)])


class FeatureChangeSerializer(serializers.Serializer):
    enabled = serializers.BooleanField()
    effective_from = serializers.DateField(required=False)
    config = serializers.DictField(required=False)
    note = serializers.CharField(required=False, allow_blank=True, max_length=255)


class FeatureDetailView(CompanyAPIView):
    serializer_class = FeatureChangeSerializer
    permission_map = {"get": "company.view", "put": "features.manage"}

    def get(self, request: Request, key: str) -> Response:
        if key not in features:
            raise NotFound(f"Unknown feature {key!r}")
        state = next(s for s in services.state(request.company) if s.definition.key == key)
        return Response(_state_json(state))

    def put(self, request: Request, key: str) -> Response:
        s = FeatureChangeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.set_feature(key, s.validated_data["enabled"], company=request.company,
                             effective_from=s.validated_data.get("effective_from"),
                             config=s.validated_data.get("config"), by=actor(request),
                             note=s.validated_data.get("note", ""))
        return self.get(request, key)


class PlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = Plan
        fields = ["code", "name", "description", "price_per_employee", "monthly_minimum",
                  "currency", "max_employees", "included_features"]


class PlanListView(APIView):
    """Public: the published plans and prices."""

    serializer_class = PlanSerializer

    permission_classes = [AllowAny]
    authentication_classes: list[Any] = []

    def get(self, request: Request) -> Response:
        return Response(PlanSerializer(Plan.objects.filter(is_public=True), many=True).data)
