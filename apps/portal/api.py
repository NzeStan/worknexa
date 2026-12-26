from __future__ import annotations

from datetime import date
from typing import Any

from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from apps.core.api import CompanyAPIView, CompanyGenericViewSet, actor
from apps.core.exceptions import InvalidInput
from apps.employees.models import Employee
from apps.features import services as features

from . import services
from .models import ChangeRequest


class OverviewView(CompanyAPIView):
    """The signed-in employee's own page: details, bank account (masked), leave balances,
    latest payslips, earned so far, this month's attendance, pending requests. Sections appear
    only for features the company uses."""

    feature_required = "portal"
    permission_map = {"get": None}

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request: Request) -> Response:
        return Response(services.overview(services.employee_for(request.user)))


class MyAttendanceView(CompanyAPIView):
    """Your own attendance, day by day: ``?year=2026&month=3`` (default: this month)."""

    feature_required = "portal"
    permission_map = {"get": None}

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request: Request) -> Response:
        features.require("attendance")
        emp = services.employee_for(request.user)
        today = timezone.localdate()
        try:
            year = int(request.query_params.get("year", today.year))
            month = int(request.query_params.get("month", today.month))
            start = date(year, month, 1)
        except ValueError:
            raise InvalidInput("year and month must be a valid month") from None
        from apps.payroll.engine import month_bounds

        end = min(month_bounds(year, month)[1], today)
        return Response({"summary": services.attendance_summary(emp, start, end),
                         "days": services.attendance_days(emp, start, end)})


class ChangeRequestSerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source="employee.full_name", read_only=True)

    class Meta:
        model = ChangeRequest
        fields = ["uuid", "employee_name", "kind", "changes", "previous", "reason", "status",
                  "decided_at", "decision_note", "created_at"]
        read_only_fields = fields


class ProfileChangeSerializer(serializers.Serializer):
    changes = serializers.DictField(help_text='e.g. {"phone": "0803...", "custom:next_of_kin":'
                                              ' "..."}')
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class BankChangeSerializer(serializers.Serializer):
    bank_code = serializers.CharField(max_length=10)
    bank_name = serializers.CharField(max_length=100)
    account_number = serializers.CharField(max_length=20)
    account_name = serializers.CharField(max_length=150, required=False, allow_blank=True,
                                         default="")
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class MyChangesViewSet(CompanyGenericViewSet):
    """Your own requests to change your details (``profile/``) or salary account (``bank/``).
    They go through the company's approval chains (``profile_change``, ``bank_change``)."""

    serializer_class = ChangeRequestSerializer
    feature_required = "portal"
    permission_map = {"list": None, "retrieve": None, "profile": None, "bank": None,
                      "cancel": None}

    def get_queryset(self) -> Any:
        if getattr(self, "swagger_fake_view", False):
            return ChangeRequest.objects.none()
        return ChangeRequest.objects.filter(employee=services.employee_for(self.request.user))

    @action(detail=False, methods=["post"], serializer_class=ProfileChangeSerializer)
    def profile(self, request: Request) -> Response:
        s = ProfileChangeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        cr = services.request_profile_change(services.employee_for(request.user),
                                             s.validated_data["changes"], by=actor(request),
                                             reason=s.validated_data["reason"])
        cr.refresh_from_db()
        return Response(ChangeRequestSerializer(cr).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["post"], serializer_class=BankChangeSerializer)
    def bank(self, request: Request) -> Response:
        s = BankChangeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = dict(s.validated_data)
        reason = d.pop("reason")
        cr = services.request_bank_change(services.employee_for(request.user), d,
                                          by=actor(request), reason=reason)
        return Response(ChangeRequestSerializer(cr).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def cancel(self, request: Request, uuid: str | None = None) -> Response:
        cr = services.cancel_change(self.get_object(), by=actor(request))
        return Response(ChangeRequestSerializer(cr).data)


class CompanyChangesViewSet(CompanyGenericViewSet):
    """Everyone's change requests (for HR). Decisions are made at ``/approval-requests/``."""

    serializer_class = ChangeRequestSerializer
    feature_required = "portal"
    permission_map = {"list": "employees.manage", "retrieve": "employees.manage"}
    filterset_fields = ["status", "kind"]

    def get_queryset(self) -> Any:
        return ChangeRequest.objects.select_related("employee")


class InviteSerializer(serializers.Serializer):
    employees = serializers.ListField(child=serializers.UUIDField(), required=False,
                                      help_text="Leave out to invite everyone not yet invited")
    accept_url = serializers.URLField(required=False, allow_blank=True, default="")


class InviteEmployeesView(CompanyAPIView):
    """Invite employees with an email and no account yet, with the Employee role, so they can
    use the portal. Accepting links their account to their employee record by email."""

    serializer_class = InviteSerializer
    feature_required = "portal"
    permission_map = {"post": "members.invite"}

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def post(self, request: Request) -> Response:
        s = InviteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        ids = None
        if s.validated_data.get("employees"):
            ids = list(Employee.objects.filter(uuid__in=s.validated_data["employees"])
                       .values_list("pk", flat=True))
        return Response(services.invite_employees(by=actor(request), employee_ids=ids,
                                                  accept_url=s.validated_data["accept_url"]))
