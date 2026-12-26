from __future__ import annotations

from typing import Any

from rest_framework import serializers

from apps.audit.services import log_action
from apps.core.api import CompanyViewSet, actor
from apps.core.exceptions import NotAllowed
from apps.core.serializers import CompanyRelatedField

from .models import Department, Designation, EmploymentCategory, Grade, Location
from .services import validate_parent

MANAGE = {"list": "organisation.view", "retrieve": "organisation.view",
          "create": "organisation.manage", "partial_update": "organisation.manage",
          "destroy": "organisation.manage"}
BASE_FIELDS = ["uuid", "code", "name", "is_active", "created_at"]


class _CodedSerializer(serializers.ModelSerializer):
    def validate_code(self, value: str) -> str:
        qs = self.Meta.model.objects.filter(code=value)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("This code is already used")
        return value


class DepartmentSerializer(_CodedSerializer):
    parent = CompanyRelatedField(Department, required=False, allow_null=True)

    class Meta:
        model = Department
        fields = [*BASE_FIELDS, "parent"]
        read_only_fields = ["uuid", "created_at"]

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if "parent" in attrs and self.instance is not None:
            validate_parent(self.instance, attrs["parent"])
        return attrs


class LocationSerializer(_CodedSerializer):
    class Meta:
        model = Location
        fields = [*BASE_FIELDS, "address", "state", "timezone"]
        read_only_fields = ["uuid", "created_at"]


class DesignationSerializer(_CodedSerializer):
    class Meta:
        model = Designation
        fields = BASE_FIELDS
        read_only_fields = ["uuid", "created_at"]


class GradeSerializer(_CodedSerializer):
    class Meta:
        model = Grade
        fields = [*BASE_FIELDS, "level"]
        read_only_fields = ["uuid", "created_at"]


class CategorySerializer(_CodedSerializer):
    class Meta:
        model = EmploymentCategory
        fields = BASE_FIELDS
        read_only_fields = ["uuid", "created_at"]


class _CodedViewSet(CompanyViewSet):
    permission_map = MANAGE
    filterset_fields = ["is_active", "code"]

    def get_queryset(self) -> Any:
        return self.serializer_class.Meta.model.objects.all()

    def perform_create(self, serializer: Any) -> None:
        obj = serializer.save()
        log_action(f"{obj._meta.model_name}.created", actor=actor(self.request), target=obj)

    def perform_update(self, serializer: Any) -> None:
        obj = serializer.save()
        log_action(f"{obj._meta.model_name}.updated", actor=actor(self.request), target=obj,
                   changes={k: str(v) for k, v in serializer.validated_data.items()})

    def perform_destroy(self, instance: Any) -> None:
        from django.db.models import ProtectedError

        try:
            instance.delete()
        except ProtectedError:
            raise NotAllowed("This record is in use; mark it inactive instead",
                             code="in_use") from None
        log_action(f"{instance._meta.model_name}.deleted", actor=actor(self.request),
                   changes={"code": instance.code})


class DepartmentViewSet(_CodedViewSet):
    serializer_class = DepartmentSerializer


class LocationViewSet(_CodedViewSet):
    serializer_class = LocationSerializer


class DesignationViewSet(_CodedViewSet):
    serializer_class = DesignationSerializer


class GradeViewSet(_CodedViewSet):
    serializer_class = GradeSerializer


class CategoryViewSet(_CodedViewSet):
    serializer_class = CategorySerializer
