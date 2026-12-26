from __future__ import annotations

from typing import Any

from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from apps.audit.services import log_action
from apps.core.api import CompanyAPIView, CompanyGenericViewSet, actor
from apps.core.exceptions import NotAllowed

from . import services
from .models import Company


class CompanySerializer(serializers.ModelSerializer):
    plan = serializers.SlugRelatedField(slug_field="code", read_only=True)

    class Meta:
        model = Company
        fields = ["uuid", "name", "slug", "legal_name", "rc_number", "industry", "email", "phone",
                  "address", "country", "timezone", "payroll_currency", "logo", "status", "plan",
                  "created_at"]
        read_only_fields = ["uuid", "slug", "status", "plan", "created_at"]


class CompanyView(CompanyAPIView):
    serializer_class = CompanySerializer
    permission_map = {"get": "company.view", "patch": "company.manage"}

    def get(self, request: Request) -> Response:
        return Response(CompanySerializer(request.company).data)

    def patch(self, request: Request) -> Response:
        s = CompanySerializer(request.company, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        log_action("company.updated", actor=actor(request), target=request.company,
                   changes={k: str(v) for k, v in s.validated_data.items()})
        return Response(s.data)


class CompanyActivateView(CompanyAPIView):
    serializer_class = CompanySerializer
    permission_map = {"post": "company.manage"}

    def post(self, request: Request) -> Response:
        company = services.activate(request.company, by=actor(request))
        return Response(CompanySerializer(company).data)


class MemberSerializer(serializers.Serializer):
    uuid = serializers.UUIDField(read_only=True)
    email = serializers.EmailField(source="user.email", read_only=True)
    first_name = serializers.CharField(source="user.first_name", read_only=True)
    last_name = serializers.CharField(source="user.last_name", read_only=True)
    is_owner = serializers.BooleanField(read_only=True)
    is_active = serializers.BooleanField(read_only=True)
    roles = serializers.SerializerMethodField()

    def get_roles(self, obj: Any) -> list[dict[str, Any]]:
        return [{"role": a.role.name, "scope": a.scope,
                 "department": str(a.department.uuid) if a.department else None}
                for a in obj.role_assignments.select_related("role", "department")]


class MemberViewSet(CompanyGenericViewSet):
    serializer_class = MemberSerializer
    permission_map = {"list": "members.invite", "retrieve": "members.invite",
                      "deactivate": "members.manage", "reactivate": "members.manage"}

    def get_queryset(self) -> Any:
        from apps.accounts.models import Membership

        if getattr(self, "swagger_fake_view", False):
            return Membership.objects.none()
        return Membership.objects.select_related("user").filter(company=self.request.company)

    @action(detail=True, methods=["post"])
    def deactivate(self, request: Request, uuid: str | None = None) -> Response:
        m = self.get_object()
        if m.is_owner:
            raise NotAllowed("The company owner cannot be deactivated", code="owner")
        m.is_active = False
        m.save(update_fields=["is_active", "updated_at"])
        log_action("member.deactivated", actor=actor(request), target=m)
        return Response(MemberSerializer(m).data)

    @action(detail=True, methods=["post"])
    def reactivate(self, request: Request, uuid: str | None = None) -> Response:
        m = self.get_object()
        m.is_active = True
        m.save(update_fields=["is_active", "updated_at"])
        log_action("member.reactivated", actor=actor(request), target=m)
        return Response(MemberSerializer(m).data)
