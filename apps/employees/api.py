from __future__ import annotations

from typing import Any

from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from apps.audit.services import log_action
from apps.core.api import CompanyViewSet, actor
from apps.core.exceptions import PermissionRequired
from apps.core.serializers import CompanyRelatedField
from apps.organisation.models import (
    Department,
    Designation,
    EmploymentCategory,
    Grade,
    Location,
)
from apps.permissions import services as perms

from . import services
from .models import Assignment, BankAccount, CustomFieldDefinition, Employee


class AssignmentSerializer(serializers.ModelSerializer):
    department = CompanyRelatedField(Department, required=False, allow_null=True)
    location = CompanyRelatedField(Location, required=False, allow_null=True)
    designation = CompanyRelatedField(Designation, required=False, allow_null=True)
    grade = CompanyRelatedField(Grade, required=False, allow_null=True)
    category = CompanyRelatedField(EmploymentCategory, required=False, allow_null=True)
    supervisor = CompanyRelatedField(Employee, required=False, allow_null=True)

    class Meta:
        model = Assignment
        fields = ["uuid", "effective_from", "effective_to", "department", "location",
                  "designation", "grade", "category", "supervisor", "pay_group", "note"]
        read_only_fields = ["uuid", "effective_to"]


class EmployeeSerializer(serializers.ModelSerializer):
    current_assignment = serializers.SerializerMethodField()
    assignment = AssignmentSerializer(write_only=True, required=False)
    custom_fields = serializers.DictField(required=False)

    class Meta:
        model = Employee
        fields = ["uuid", "employee_number", "first_name", "last_name", "other_names", "email",
                  "phone", "gender", "date_of_birth", "hire_date", "exit_date", "status",
                  "custom_fields", "current_assignment", "assignment", "created_at"]
        read_only_fields = ["uuid", "created_at"]
        extra_kwargs = {"employee_number": {"required": False}}

    def get_current_assignment(self, obj: Employee) -> dict[str, Any] | None:
        a = services.current_assignment(obj)
        return AssignmentSerializer(a).data if a else None

    def validate_employee_number(self, value: str) -> str:
        qs = Employee.objects.filter(employee_number=value)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("This employee number is already used")
        return value

    def create(self, validated: dict[str, Any]) -> Employee:
        assignment = validated.pop("assignment", None)
        custom = validated.pop("custom_fields", None)
        return services.create_employee(by=actor(self.context["request"]),
                                        assignment=dict(assignment) if assignment else {},
                                        custom_fields=custom, **validated)

    def update(self, instance: Employee, validated: dict[str, Any]) -> Employee:
        validated.pop("assignment", None)
        custom = validated.pop("custom_fields", None)
        for k, v in validated.items():
            setattr(instance, k, v)
        if custom is not None:
            instance.custom_fields = services.clean_custom_fields(
                custom, existing=instance.custom_fields, partial=True)
        instance.save()
        return instance


class BankAccountSerializer(serializers.ModelSerializer):
    account_number = serializers.CharField(write_only=True, min_length=10, max_length=10)
    masked_number = serializers.CharField(read_only=True)

    class Meta:
        model = BankAccount
        fields = ["uuid", "bank_code", "bank_name", "account_number", "masked_number",
                  "account_name", "is_primary", "verified_at", "created_at"]
        read_only_fields = ["uuid", "verified_at", "created_at"]

    def validate_account_number(self, value: str) -> str:
        if not value.isdigit():
            raise serializers.ValidationError("A NUBAN account number is 10 digits")
        return value


class EmployeeViewSet(CompanyViewSet):
    serializer_class = EmployeeSerializer
    permission_map = {"list": "employees.view", "retrieve": "employees.view",
                      "create": "employees.manage", "partial_update": "employees.manage",
                      "destroy": "employees.manage", "assignments": "employees.view",
                      "bank_accounts": "employees.view_pay"}
    filterset_fields = ["status", "employee_number"]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self) -> Any:
        qs = Employee.objects.all()
        if getattr(self, "swagger_fake_view", False):
            return qs.none()
        if self.action in ("list", "retrieve", "assignments", "bank_accounts"):
            code = self.permission_map[self.action]
            ids = services.visible_employee_ids(perms.reach(self.request.membership, code))
            if ids is not None:
                qs = qs.filter(pk__in=ids)
        return qs

    def perform_update(self, serializer: Any) -> None:
        employee = serializer.save()
        log_action("employee.updated", actor=actor(self.request), target=employee,
                   changes={"fields": sorted(serializer.validated_data)})

    @action(detail=True, methods=["get", "post"])
    def assignments(self, request: Request, uuid: str | None = None) -> Response:
        """GET: job history. POST: start a new job record from a date."""
        employee = self.get_object()
        if request.method == "GET":
            rows = Assignment.objects.filter(employee=employee)
            return Response(AssignmentSerializer(rows, many=True).data)
        perms.require(request.membership, "employees.manage", company_wide=True)
        s = AssignmentSerializer(data=request.data, context={"request": request})
        s.is_valid(raise_exception=True)
        data = dict(s.validated_data)
        start = data.pop("effective_from")
        a = services.change_assignment(employee, effective_from=start, by=actor(request), **data)
        return Response(AssignmentSerializer(a).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get", "post"], url_path="bank-accounts")
    def bank_accounts(self, request: Request, uuid: str | None = None) -> Response:
        employee = self.get_object()
        if request.method == "GET":
            rows = BankAccount.objects.filter(employee=employee)
            return Response(BankAccountSerializer(rows, many=True).data)
        if not perms.has_company_perm(request.membership, "employees.manage_bank"):
            raise PermissionRequired("You need the 'employees.manage_bank' permission")
        s = BankAccountSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        if s.validated_data.get("is_primary", True):
            BankAccount.objects.filter(employee=employee).update(is_primary=False)
        acct = s.save(employee=employee)
        log_action("employee.bank_added", actor=actor(request), target=employee,
                   changes={"bank_code": acct.bank_code, "account": acct.masked_number})
        return Response(BankAccountSerializer(acct).data, status=status.HTTP_201_CREATED)


class CustomFieldSerializer(serializers.ModelSerializer):
    class Meta:
        model = CustomFieldDefinition
        fields = ["uuid", "key", "label", "field_type", "choices", "required", "help_text",
                  "visible_to_employee", "editable_by_employee", "order", "is_active"]
        read_only_fields = ["uuid"]

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        ftype = attrs.get("field_type", getattr(self.instance, "field_type", "text"))
        choices = attrs.get("choices", getattr(self.instance, "choices", []))
        if ftype == "choice" and not choices:
            raise serializers.ValidationError({"choices": "A choice field needs choices"})
        key = attrs.get("key")
        if key:
            qs = CustomFieldDefinition.objects.filter(key=key)
            if self.instance is not None:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError({"key": "This key is already used"})
        return attrs


class CustomFieldViewSet(CompanyViewSet):
    serializer_class = CustomFieldSerializer
    permission_map = {"list": "employees.view", "retrieve": "employees.view",
                      "create": "custom_fields.manage", "partial_update": "custom_fields.manage",
                      "destroy": "custom_fields.manage"}

    def get_queryset(self) -> Any:
        return CustomFieldDefinition.objects.all()
