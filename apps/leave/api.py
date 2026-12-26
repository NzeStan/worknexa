from __future__ import annotations

from typing import Any

from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response

from apps.audit.services import log_action
from apps.core.api import CompanyAPIView, CompanyGenericViewSet, CompanyViewSet, actor
from apps.core.exceptions import InvalidInput, PermissionRequired
from apps.core.serializers import CompanyRelatedField
from apps.employees.models import Employee
from apps.employees.services import visible_employee_ids
from apps.permissions import services as perms

from . import services
from .models import LeaveEntitlement, LeaveLedgerEntry, LeaveRequest, LeaveType


def own_employee(request: Request) -> Employee | None:
    return Employee.objects.filter(user=request.user).first()


def reachable(request: Request, code: str) -> Any:
    ids = visible_employee_ids(perms.reach(request.membership, code))
    qs = Employee.objects.all()
    return qs if ids is None else qs.filter(pk__in=ids)


# --------------------------------------------------------------------------- types


class LeaveTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeaveType
        fields = ["uuid", "code", "name", "description", "entitlement_days", "accrual",
                  "day_count", "pay_percentage", "carry_forward_max", "allow_half_day",
                  "allow_negative", "requires_document", "document_after_days",
                  "min_notice_days", "max_days_per_request", "eligible_after_months",
                  "eligible_genders", "is_active", "order"]
        read_only_fields = ["uuid"]

    def validate_code(self, value: str) -> str:
        qs = LeaveType.objects.filter(code=value)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("This code is already used")
        return value

    def validate_pay_percentage(self, value: Any) -> Any:
        if not 0 <= value <= 100:
            raise serializers.ValidationError("Between 0 and 100")
        return value


class LeaveTypeViewSet(CompanyViewSet):
    serializer_class = LeaveTypeSerializer
    feature_required = "leave"
    permission_map = {"list": "leave.view", "retrieve": "leave.view",
                      "create": "leave.manage", "partial_update": "leave.manage",
                      "destroy": "leave.manage", "seed": "leave.manage"}

    def get_queryset(self) -> Any:
        return LeaveType.objects.all()

    def perform_destroy(self, instance: LeaveType) -> None:
        if instance.requests.exists():
            instance.is_active = False
            instance.save(update_fields=["is_active", "updated_at"])
        else:
            instance.delete()

    @action(detail=False, methods=["post"])
    def seed(self, request: Request) -> Response:
        """Add a starter set of leave types to edit (skips codes that already exist)."""
        created = services.seed_starter_types(by=actor(request))
        return Response(LeaveTypeSerializer(created, many=True).data,
                        status=status.HTTP_201_CREATED)


class EntitlementSerializer(serializers.ModelSerializer):
    leave_type = CompanyRelatedField(LeaveType)

    class Meta:
        model = LeaveEntitlement
        fields = ["uuid", "leave_type", "scope", "scope_ref", "days", "effective_from"]
        read_only_fields = ["uuid"]


class EntitlementViewSet(CompanyViewSet):
    """Different entitlements for a group (``grade:<uuid>``, ``pay_group:<key>``,
    ``category:<uuid>``, ``department:<uuid>``, ``location:<uuid>``) or one employee."""

    serializer_class = EntitlementSerializer
    feature_required = "leave"
    permission_map = {"list": "leave.view", "retrieve": "leave.view",
                      "create": "leave.manage", "partial_update": "leave.manage",
                      "destroy": "leave.manage"}

    def get_queryset(self) -> Any:
        return LeaveEntitlement.objects.select_related("leave_type")


# --------------------------------------------------------------------------- requests


class LeaveRequestSerializer(serializers.ModelSerializer):
    employee = CompanyRelatedField(Employee, required=False)
    employee_name = serializers.CharField(source="employee.full_name", read_only=True)
    leave_type = CompanyRelatedField(LeaveType, slug_field="code")
    handover_to = CompanyRelatedField(Employee, required=False, allow_null=True)

    class Meta:
        model = LeaveRequest
        fields = ["uuid", "employee", "employee_name", "leave_type", "start_date", "end_date",
                  "half_day", "days", "leave_year", "reason", "document", "handover_to",
                  "status", "decided_at", "decision_note", "created_at"]
        read_only_fields = ["uuid", "days", "leave_year", "status", "decided_at",
                            "decision_note", "created_at"]


class CancelSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, default="")


class LeaveRequestViewSet(CompanyViewSet):
    """Employees request their own leave (``leave.request``); HR can record leave for anyone
    (``leave.manage``). Approval runs through the company's chain for ``leave`` at
    ``/approval-requests/``."""

    serializer_class = LeaveRequestSerializer
    feature_required = "leave"
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    permission_map = {"list": "leave.view", "retrieve": "leave.view", "create": None,
                      "cancel": None}
    http_method_names = ["get", "post", "head", "options"]
    filterset_fields = ["status", "leave_year"]

    def get_queryset(self) -> Any:
        qs = LeaveRequest.objects.select_related("employee", "leave_type")
        if getattr(self, "swagger_fake_view", False):
            return qs.none()
        if self.action in ("list", "retrieve"):
            qs = qs.filter(employee__in=reachable(self.request, "leave.view"))
        return qs

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        mine = own_employee(request)
        employee = d.get("employee") or mine
        if employee is None:
            raise InvalidInput("Choose the employee", code="employee_required")
        on_behalf = mine is None or employee.pk != mine.pk
        if on_behalf:
            perms.require(request.membership, "leave.manage", company_wide=True)
        else:
            perms.require(request.membership, "leave.request")
        req = services.request_leave(employee, d["leave_type"], d["start_date"], d["end_date"],
                                     by=actor(request), half_day=d.get("half_day", False),
                                     reason=d.get("reason", ""), document=d.get("document"),
                                     handover_to=d.get("handover_to"), on_behalf=on_behalf)
        return Response(self.get_serializer(req).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def cancel(self, request: Request, uuid: str | None = None) -> Response:
        req = LeaveRequest.objects.filter(uuid=uuid).first()
        if req is None:
            raise NotFound()
        s = CancelSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        can_manage = perms.has_company_perm(request.membership, "leave.manage")
        req = services.cancel_request(req, by=actor(request), note=s.validated_data["note"],
                                      can_manage=can_manage)
        return Response(self.get_serializer(req).data)


# --------------------------------------------------------------------------- balances


@extend_schema(responses=OpenApiTypes.OBJECT)
class BalanceView(CompanyAPIView):
    """Balances for every active leave type: ``?employee=<uuid>&on=YYYY-MM-DD``.
    Without ``employee``, your own."""

    feature_required = "leave"
    permission_map = {"get": "leave.view"}

    def get(self, request: Request) -> Response:
        on = request.query_params.get("on")
        on_date = serializers.DateField().to_internal_value(on) if on else timezone.localdate()
        wanted = request.query_params.get("employee")
        if wanted:
            employee = reachable(request, "leave.view").filter(uuid=wanted).first()
            if employee is None:
                raise NotFound()
        else:
            employee = own_employee(request)
            if employee is None:
                raise InvalidInput("Choose the employee", code="employee_required")
        result = [services.balance(employee, lt, on=on_date).as_dict()
                  for lt in LeaveType.objects.filter(is_active=True)]
        return Response({"employee": str(employee.uuid), "on": on_date, "balances": result})


class LedgerSerializer(serializers.ModelSerializer):
    employee = CompanyRelatedField(Employee)
    leave_type = CompanyRelatedField(LeaveType, slug_field="code")
    created_by = serializers.EmailField(source="created_by.email", default=None, read_only=True)

    class Meta:
        model = LeaveLedgerEntry
        fields = ["uuid", "employee", "leave_type", "leave_year", "kind", "days", "note",
                  "created_by", "created_at"]
        read_only_fields = ["uuid", "created_by", "created_at"]
        extra_kwargs = {"leave_year": {"required": False}, "kind": {"required": False}}


class LedgerViewSet(CompanyGenericViewSet):
    """Opening balances and adjustments (append-only)."""

    serializer_class = LedgerSerializer
    feature_required = "leave"
    permission_map = {"list": "leave.manage", "retrieve": "leave.manage",
                      "create": "leave.manage"}
    filterset_fields = ["leave_year", "kind"]

    def get_queryset(self) -> Any:
        return LeaveLedgerEntry.objects.select_related("employee", "leave_type", "created_by")

    def create(self, request: Request) -> Response:
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        if not perms.has_company_perm(request.membership, "leave.manage"):
            raise PermissionRequired("You need the 'leave.manage' permission")
        entry = services.adjust_balance(d["employee"], d["leave_type"], d["days"],
                                        by=actor(request), note=d.get("note", ""),
                                        leave_year=d.get("leave_year"),
                                        kind=d.get("kind") or LeaveLedgerEntry.Kind.ADJUSTMENT)
        log_action("leave.ledger_entry", actor=actor(request), target=entry)
        return Response(self.get_serializer(entry).data, status=status.HTTP_201_CREATED)
