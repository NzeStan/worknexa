from __future__ import annotations

from typing import Any

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.request import Request
from rest_framework.response import Response

from apps.core.api import CompanyAPIView, actor
from apps.features import services as feature_services
from apps.permissions import services as perms

from . import services
from .models import SettingValue
from .registry import settings_registry


def _definition_json(d: Any, company: Any) -> dict[str, Any]:
    return {"key": d.key, "label": d.label, "type": d.type, "description": d.description,
            "category": d.category, "choices": list(d.choices), "minimum": d.minimum,
            "maximum": d.maximum, "nullable": d.nullable, "scopes": list(d.scopes),
            "feature": d.feature,
            "feature_enabled": feature_services.is_enabled(d.feature, company) if d.feature
            else True}


class SettingStateSerializer(serializers.Serializer):
    key = serializers.CharField()
    label = serializers.CharField()
    type = serializers.CharField()
    category = serializers.CharField()
    scopes = serializers.ListField(child=serializers.CharField())
    value = serializers.JSONField(allow_null=True)
    source = serializers.CharField()
    effective_from = serializers.DateField(allow_null=True)


class SettingListView(CompanyAPIView):
    """All settings with their current company-level value and where it came from.

    Query ``?group=pay_group:daily&employee=<uuid>&on=2026-03-01`` to see what applies to a
    group or person on a date.
    """

    serializer_class = SettingStateSerializer

    permission_map = {"get": "settings.view"}

    @extend_schema(operation_id="settings_list", responses=SettingStateSerializer(many=True))
    def get(self, request: Request) -> Response:
        on = serializers.DateField(required=False).to_internal_value(
            request.query_params["on"]) if request.query_params.get("on") else None
        groups = request.query_params.getlist("group")
        employee = request.query_params.get("employee") or None
        resolved = services.resolve_many(company=request.company, on=on, groups=groups,
                                         employee=employee)
        result = []
        for d in settings_registry:
            r = resolved[d.key]
            result.append({**_definition_json(d, request.company), "value": r.value,
                           "source": r.layer, "source_ref": r.scope_ref,
                           "effective_from": r.effective_from})
        return Response(result)


class SettingChangeSerializer(serializers.Serializer):
    value = serializers.JSONField(allow_null=True)
    scope = serializers.ChoiceField(choices=["company", "group", "employee"], default="company")
    scope_ref = serializers.CharField(required=False, allow_blank=True, default="")
    effective_from = serializers.DateField(required=False)
    note = serializers.CharField(required=False, allow_blank=True, max_length=255)
    allow_backdate = serializers.BooleanField(required=False, default=False)


class HistorySerializer(serializers.ModelSerializer):
    changed_by = serializers.EmailField(source="changed_by.email", read_only=True, default=None)

    class Meta:
        model = SettingValue
        fields = ["scope", "scope_ref", "value", "effective_from", "note", "changed_by",
                  "created_at"]


class SettingDetailView(CompanyAPIView):
    serializer_class = SettingChangeSerializer
    permission_map = {"get": "settings.view", "put": "settings.manage",
                      "delete": "settings.manage"}

    def get(self, request: Request, key: str) -> Response:
        if key not in settings_registry:
            raise NotFound(f"Unknown setting {key!r}")
        d = settings_registry.get(key)
        r = services.resolve_detail(key, company=request.company)
        history = SettingValue.objects.filter(key=key).select_related("changed_by")
        return Response({**_definition_json(d, request.company), "value": r.value,
                         "source": r.layer, "effective_from": r.effective_from,
                         "default": d.default,
                         "versions": HistorySerializer(history, many=True).data})

    def put(self, request: Request, key: str) -> Response:
        s = SettingChangeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        if d["allow_backdate"]:
            perms.require(request.membership, "settings.backdate", company_wide=True)
        services.set_value(key, d["value"], company=request.company, scope=d["scope"],
                           scope_ref=d.get("scope_ref", ""),
                           effective_from=d.get("effective_from"), by=actor(request),
                           note=d.get("note", ""), allow_backdate=d["allow_backdate"])
        return self.get(request, key)

    def delete(self, request: Request, key: str) -> Response:
        """Remove a scheduled (future) version: ?effective_from=&scope=&scope_ref="""
        q = request.query_params
        effective_from = serializers.DateField().to_internal_value(q.get("effective_from", ""))
        services.clear_value(key, company=request.company, scope=q.get("scope", "company"),
                             scope_ref=q.get("scope_ref", ""), effective_from=effective_from,
                             by=actor(request))
        return self.get(request, key)
