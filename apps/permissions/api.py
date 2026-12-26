from __future__ import annotations

from typing import Any

from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response

from apps.audit.services import log_action
from apps.core.api import CompanyAPIView, CompanyViewSet, actor
from apps.core.exceptions import NotAllowed
from apps.core.serializers import CompanyRelatedField
from apps.organisation.models import Department

from . import services
from .models import Role, RoleAssignment
from .registry import PERMISSIONS, SCOPES


class CatalogueSerializer(serializers.Serializer):
    permissions = serializers.ListField(child=serializers.DictField())
    scopes = serializers.ListField(child=serializers.CharField())


class PermissionCatalogueView(CompanyAPIView):
    serializer_class = CatalogueSerializer
    permission_map = {"get": "roles.manage"}

    def get(self, request: Request) -> Response:
        return Response({"permissions": [{"code": k, "description": v}
                                         for k, v in PERMISSIONS.items()],
                         "scopes": list(SCOPES)})


class RoleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Role
        fields = ["uuid", "name", "description", "permissions", "default_scope", "is_system",
                  "created_at"]
        read_only_fields = ["uuid", "is_system", "created_at"]

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        current = getattr(self.instance, "permissions", [])
        probe = Role(permissions=attrs.get("permissions", current),
                     default_scope=attrs.get("default_scope",
                                             getattr(self.instance, "default_scope", "company")))
        probe.clean_permissions()
        return attrs


class RoleViewSet(CompanyViewSet):
    serializer_class = RoleSerializer
    permission_map = {a: "roles.manage" for a in
                      ("list", "retrieve", "create", "partial_update", "destroy")}

    def get_queryset(self) -> Any:
        return Role.objects.all()

    def perform_create(self, serializer: Any) -> None:
        role = serializer.save()
        log_action("role.created", actor=actor(self.request), target=role,
                   changes={"permissions": role.permissions})

    def perform_update(self, serializer: Any) -> None:
        role = serializer.save()
        log_action("role.updated", actor=actor(self.request), target=role,
                   changes={"permissions": role.permissions})

    def perform_destroy(self, instance: Role) -> None:
        if instance.is_system:
            raise NotAllowed("Starter roles can be edited but not deleted", code="system_role")
        if instance.assignments.exists():
            raise NotAllowed("Remove this role from members first", code="role_in_use")
        log_action("role.deleted", actor=actor(self.request), target=instance)
        instance.delete()


class MemberField(serializers.SlugRelatedField):
    """A membership of the current company, by UUID."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("slug_field", "uuid")
        super().__init__(**kwargs)

    def get_queryset(self) -> Any:
        from apps.accounts.models import Membership

        request = self.context.get("request")
        return Membership.objects.filter(company=getattr(request, "company", None))


class RoleAssignmentSerializer(serializers.ModelSerializer):
    member = MemberField(source="membership")
    role = CompanyRelatedField(Role)
    department = CompanyRelatedField(Department, required=False, allow_null=True)

    class Meta:
        model = RoleAssignment
        fields = ["uuid", "member", "role", "scope", "department", "created_at"]
        read_only_fields = ["uuid", "created_at"]

    def validate_scope(self, value: str) -> str:
        if value not in SCOPES:
            raise serializers.ValidationError(f"Choose one of {', '.join(SCOPES)}")
        return value


class RoleAssignmentViewSet(CompanyViewSet):
    serializer_class = RoleAssignmentSerializer
    permission_map = {a: "roles.manage" for a in ("list", "retrieve", "create", "destroy")}
    http_method_names = ["get", "post", "delete", "head", "options"]

    def get_queryset(self) -> Any:
        return RoleAssignment.objects.select_related("membership", "role", "department")

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        assignment = services.assign_role(d["membership"], d["role"], scope=d.get("scope"),
                                          department=d.get("department"))
        log_action("role.assigned", actor=actor(request), target=assignment,
                   changes={"role": d["role"].name, "scope": assignment.scope})
        return Response(self.get_serializer(assignment).data, status=status.HTTP_201_CREATED)

    def perform_destroy(self, instance: RoleAssignment) -> None:
        if instance.membership.is_owner and instance.role.grants("*"):
            raise NotAllowed("The owner's full access cannot be removed", code="owner")
        log_action("role.unassigned", actor=actor(self.request), target=instance,
                   changes={"role": instance.role.name})
        instance.delete()
