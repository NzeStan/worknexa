from __future__ import annotations

from typing import Any

from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.request import Request
from rest_framework.response import Response

from apps.core.api import CompanyAPIView, CompanyGenericViewSet, CompanyViewSet, actor
from apps.core.exceptions import InvalidInput, NotAllowed
from apps.core.serializers import CompanyRelatedField
from apps.employees.models import Employee
from apps.employees.services import visible_employee_ids
from apps.features import services as features
from apps.permissions import services as perms

from . import engine, services
from .models import (
    EmployeePay,
    PayComponent,
    PayComponentRule,
    PayrollInput,
    PayrollLine,
    PayrollRun,
    PayVariable,
)
from .payslips import render_pdf, ytd_summary


def reachable(request: Request, code: str) -> Any:
    ids = visible_employee_ids(perms.reach(request.membership, code))
    return Employee.objects.all() if ids is None else Employee.objects.filter(pk__in=ids)


VIEW_MANAGE = {"list": "payroll.view", "retrieve": "payroll.view", "create": "payroll.manage",
               "partial_update": "payroll.manage", "destroy": "payroll.manage"}


# --------------------------------------------------------------------------- structure


class ComponentSerializer(serializers.ModelSerializer):
    class Meta:
        model = PayComponent
        fields = ["uuid", "code", "name", "kind", "formula", "description", "tags",
                  "applies_to", "show_on_payslip", "show_if_zero", "order", "is_active",
                  "effective_from", "effective_to"]
        read_only_fields = ["uuid"]

    def validate_code(self, value: str) -> str:
        qs = PayComponent.objects.filter(code=value)
        if self.instance is not None:
            if value != self.instance.code:
                raise serializers.ValidationError("A code cannot change; add a new component")
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists() or PayVariable.objects.filter(code=value).exists() or \
                value in engine.BASE_INPUTS or value in engine.STATUTORY:
            raise serializers.ValidationError("This name is already used")
        return value

    def validate_tags(self, value: Any) -> list[str]:
        if not isinstance(value, list) or not all(isinstance(t, str) and t.isidentifier()
                                                  for t in value):
            raise serializers.ValidationError("A list of simple names")
        return value

    def validate_applies_to(self, value: Any) -> list[str]:
        if not isinstance(value, list) or not all(isinstance(t, str) and ":" in t
                                                  for t in value):
            raise serializers.ValidationError("A list of group refs such as 'pay_group:site'")
        return value

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        code = attrs.get("code") or getattr(self.instance, "code", None)
        if "formula" in attrs:
            services.check_formula(attrs["formula"], own_code=code)
        return attrs


class ComponentViewSet(CompanyViewSet):
    """Pay components: earnings, deductions, employer contributions and working figures, each
    a formula. ``GET /payroll/variables/`` lists every name a formula can use."""

    serializer_class = ComponentSerializer
    feature_required = "payroll"
    permission_map = {**VIEW_MANAGE, "seed": "payroll.manage"}

    def get_queryset(self) -> Any:
        return PayComponent.objects.all()

    def perform_destroy(self, instance: PayComponent) -> None:
        if PayrollLine.objects.filter(values__has_key=instance.code).exists():
            raise NotAllowed("Used in a payroll already; switch it off instead",
                             code="component_in_use")
        instance.delete()

    @action(detail=False, methods=["post"])
    def seed(self, request: Request) -> Response:
        """Add the starter structure (skips codes that exist). Check every rate first."""
        return Response(services.seed_starter_structure(by=actor(request)),
                        status=status.HTTP_201_CREATED)


class RuleSerializer(serializers.ModelSerializer):
    component = CompanyRelatedField(PayComponent, slug_field="code")

    class Meta:
        model = PayComponentRule
        fields = ["uuid", "component", "scope", "scope_ref", "formula", "effective_from"]
        read_only_fields = ["uuid"]

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        comp = attrs.get("component") or self.instance.component
        if "formula" in attrs:
            services.check_formula(attrs["formula"], own_code=comp.code)
        return attrs


class RuleViewSet(CompanyViewSet):
    """A different formula for a group (``grade:<uuid>``, ``pay_group:<key>`` ...) or one
    employee (``scope_ref`` = employee uuid), from a date."""

    serializer_class = RuleSerializer
    feature_required = "payroll"
    permission_map = VIEW_MANAGE

    def get_queryset(self) -> Any:
        return PayComponentRule.objects.select_related("component")


class VariableSerializer(serializers.ModelSerializer):
    class Meta:
        model = PayVariable
        fields = ["uuid", "code", "name", "kind", "default", "description"]
        read_only_fields = ["uuid"]

    def validate_code(self, value: str) -> str:
        if self.instance is not None and value != self.instance.code:
            raise serializers.ValidationError("A code cannot change")
        clash = PayVariable.objects.filter(code=value)
        if self.instance is not None:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists() or PayComponent.objects.filter(code=value).exists() or \
                value in engine.BASE_INPUTS or value in engine.STATUTORY:
            raise serializers.ValidationError("This name is already used")
        return value


class VariableViewSet(CompanyViewSet):
    serializer_class = VariableSerializer
    feature_required = "payroll"
    permission_map = VIEW_MANAGE

    def get_queryset(self) -> Any:
        return PayVariable.objects.all()


@extend_schema(responses=OpenApiTypes.OBJECT)
class CatalogueView(CompanyAPIView):
    """Every name a pay formula may use, with its meaning."""

    feature_required = "payroll"
    permission_map = {"get": "payroll.view"}

    def get(self, request: Request) -> Response:
        return Response([{"name": k, "description": v}
                         for k, v in sorted(engine.catalogue().items())])


# --------------------------------------------------------------------------- pay records


class PayRecordSerializer(serializers.ModelSerializer):
    employee = CompanyRelatedField(Employee)

    class Meta:
        model = EmployeePay
        fields = ["uuid", "employee", "effective_from", "basis", "amount", "values", "note",
                  "created_at"]
        read_only_fields = ["uuid", "created_at"]

    def validate_amount(self, value: Any) -> Any:
        if value < 0:
            raise serializers.ValidationError("Cannot be negative")
        return value

    def validate_values(self, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise serializers.ValidationError("An object of standing values")
        standing = set(PayVariable.objects.filter(kind="standing").values_list("code",
                                                                              flat=True))
        unknown = sorted(set(value) - standing)
        if unknown:
            raise serializers.ValidationError(f"Not standing variables: {', '.join(unknown)}")
        for k, v in value.items():
            try:
                float(v)
            except (TypeError, ValueError):
                raise serializers.ValidationError(f"{k} must be a number") from None
        return {k: str(v) for k, v in value.items()}


class PayRecordViewSet(CompanyViewSet):
    """Each person's pay from a date (monthly salary or daily rate). A new record from a date
    is a raise or change; old records stay for history."""

    serializer_class = PayRecordSerializer
    feature_required = "payroll"
    permission_map = VIEW_MANAGE
    filterset_fields = ["basis"]

    def get_queryset(self) -> Any:
        qs = EmployeePay.objects.select_related("employee")
        wanted = self.request.query_params.get("employee") if self.request else None
        return qs.filter(employee__uuid=wanted) if wanted else qs

    def perform_create(self, serializer: Any) -> None:
        serializer.save(created_by=actor(self.request))


class InputSerializer(serializers.ModelSerializer):
    employee = CompanyRelatedField(Employee)
    variable = CompanyRelatedField(PayVariable, slug_field="code")

    class Meta:
        model = PayrollInput
        fields = ["uuid", "employee", "period_start", "variable", "amount", "note"]
        read_only_fields = ["uuid"]

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        start = attrs.get("period_start") or self.instance.period_start
        if start.day != 1:
            raise serializers.ValidationError({"period_start": "Use the first day of the month"})
        var = attrs.get("variable") or self.instance.variable
        if var.kind != PayVariable.Kind.PERIOD:
            raise serializers.ValidationError({"variable": "Not a per-payroll variable"})
        emp = attrs.get("employee") or self.instance.employee
        if PayrollLine.objects.filter(employee=emp, run__period_start=start,
                                      run__status__in=PayrollRun.FROZEN).exists():
            raise serializers.ValidationError("That month's payroll is submitted or approved")
        return attrs


class InputViewSet(CompanyViewSet):
    """Per-payroll values (bonus, arrears, advances) for one person and month."""

    serializer_class = InputSerializer
    feature_required = "payroll"
    permission_map = VIEW_MANAGE
    filterset_fields = ["period_start"]

    def get_queryset(self) -> Any:
        return PayrollInput.objects.select_related("employee", "variable")

    def perform_create(self, serializer: Any) -> None:
        serializer.save(created_by=actor(self.request))

    def perform_destroy(self, instance: PayrollInput) -> None:
        if PayrollLine.objects.filter(employee=instance.employee,
                                      run__period_start=instance.period_start,
                                      run__status__in=PayrollRun.FROZEN).exists():
            raise NotAllowed("That month's payroll is submitted or approved", code="frozen")
        instance.delete()


# --------------------------------------------------------------------------- runs


class RunSerializer(serializers.ModelSerializer):
    year = serializers.IntegerField(write_only=True, min_value=2000, max_value=2100)
    month = serializers.IntegerField(write_only=True, min_value=1, max_value=12)

    class Meta:
        model = PayrollRun
        fields = ["uuid", "name", "year", "month", "period_start", "period_end", "pay_date",
                  "pay_group", "status", "totals", "warnings", "calculated_at", "approved_at",
                  "note", "created_at"]
        read_only_fields = ["uuid", "period_start", "period_end", "status", "totals",
                            "warnings", "calculated_at", "approved_at", "note", "created_at"]
        extra_kwargs = {"name": {"required": False}, "pay_date": {"required": False}}


class LineSerializer(serializers.ModelSerializer):
    employee = serializers.UUIDField(source="employee.uuid", read_only=True)
    employee_number = serializers.CharField(source="employee.employee_number", read_only=True)
    employee_name = serializers.CharField(source="employee.full_name", read_only=True)

    class Meta:
        model = PayrollLine
        fields = ["uuid", "employee", "employee_number", "employee_name", "status", "error",
                  "gross", "total_deductions", "net", "employer_cost", "items", "inputs",
                  "values", "payslip_number"]
        read_only_fields = fields


class NoteSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, default="")


class PaidSerializer(serializers.Serializer):
    reference = serializers.CharField(max_length=200)


class RunViewSet(CompanyViewSet):
    """Payroll for a month: create, ``calculate`` (repeat until right), ``submit`` for the
    company's ``payroll`` approval chain, then it is frozen. ``mark-paid`` records payment."""

    serializer_class = RunSerializer
    feature_required = "payroll"
    http_method_names = ["get", "post", "head", "options"]
    filterset_fields = ["status"]
    permission_map = {"list": "payroll.view", "retrieve": "payroll.view",
                      "create": "payroll.manage", "calculate": "payroll.manage",
                      "submit": "payroll.manage", "cancel": "payroll.manage",
                      "mark_paid": "payroll.manage", "lines": "payroll.view",
                      "exclude": "payroll.manage", "include": "payroll.manage",
                      "schedule": "payroll.view"}

    def get_queryset(self) -> Any:
        return PayrollRun.objects.all()

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        run = services.create_run(d["year"], d["month"], by=actor(request),
                                  pay_group=d.get("pay_group", ""), name=d.get("name", ""),
                                  pay_date=d.get("pay_date"))
        return Response(self.get_serializer(run).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def calculate(self, request: Request, uuid: str | None = None) -> Response:
        run = services.calculate(self.get_object(), by=actor(request))
        return Response(self.get_serializer(run).data)

    @action(detail=True, methods=["post"])
    def submit(self, request: Request, uuid: str | None = None) -> Response:
        run = services.submit(self.get_object(), by=actor(request))
        run.refresh_from_db()
        return Response(self.get_serializer(run).data)

    @action(detail=True, methods=["post"], serializer_class=NoteSerializer)
    def cancel(self, request: Request, uuid: str | None = None) -> Response:
        s = NoteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        run = services.cancel(self.get_object(), by=actor(request), note=s.validated_data["note"])
        return Response(RunSerializer(run).data)

    @action(detail=True, methods=["post"], url_path="mark-paid", serializer_class=PaidSerializer)
    def mark_paid(self, request: Request, uuid: str | None = None) -> Response:
        s = PaidSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        run = services.mark_paid(self.get_object(), by=actor(request),
                                 reference=s.validated_data["reference"])
        return Response(RunSerializer(run).data)

    @action(detail=True, methods=["get"], serializer_class=LineSerializer)
    def lines(self, request: Request, uuid: str | None = None) -> Response:
        qs = self.get_object().lines.select_related("employee")
        if request.query_params.get("status"):
            qs = qs.filter(status=request.query_params["status"])
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(LineSerializer(page, many=True).data)

    def _line(self, uuid: str, line_uuid: str) -> PayrollLine:
        line = self.get_object().lines.filter(uuid=line_uuid).first()
        if line is None:
            raise NotFound()
        return line

    @extend_schema(parameters=[OpenApiParameter("line_uuid", OpenApiTypes.UUID,
                                                OpenApiParameter.PATH)])
    @action(detail=True, methods=["post"], url_path=r"lines/(?P<line_uuid>[^/.]+)/exclude",
            serializer_class=NoteSerializer)
    def exclude(self, request: Request, uuid: str | None = None,
                line_uuid: str = "") -> Response:
        s = NoteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        line = self._line(uuid, line_uuid)
        services.exclude_line(line, by=actor(request), reason=s.validated_data["note"])
        return Response(LineSerializer(line).data)

    @extend_schema(parameters=[OpenApiParameter("line_uuid", OpenApiTypes.UUID,
                                                OpenApiParameter.PATH)])
    @action(detail=True, methods=["post"], url_path=r"lines/(?P<line_uuid>[^/.]+)/include",
            serializer_class=NoteSerializer)
    def include(self, request: Request, uuid: str | None = None,
                line_uuid: str = "") -> Response:
        line = self._line(uuid, line_uuid)
        services.exclude_line(line, by=actor(request), reason="", include=True)
        return Response(LineSerializer(line).data)

    @action(detail=True, methods=["get"], url_path="schedule.csv")
    def schedule(self, request: Request, uuid: str | None = None) -> HttpResponse:
        """Remittance schedule: ``?components=paye&fields=state,custom:tax_id``, or
        ``?components=pension,employer_pension&fields=custom:pfa,custom:rsa_pin``."""
        features.require("payroll.remittance_files")
        run = self.get_object()
        comps = [c for c in request.query_params.get("components", "").split(",") if c]
        fields = [f for f in request.query_params.get("fields", "").split(",") if f]
        body = services.schedule_csv(run, comps, fields)
        resp = HttpResponse(body, content_type="text/csv")
        resp["Content-Disposition"] = (f'attachment; filename="{run.period_start:%Y-%m}-'
                                       f'{"-".join(comps)}.csv"')
        return resp


# --------------------------------------------------------------------------- payslips


class PayslipViewSet(CompanyGenericViewSet):
    """Approved payslips. Everyone sees the payslips their role reaches (their own, by
    default); ``/pdf/`` downloads one."""

    serializer_class = LineSerializer
    feature_required = "payroll.payslips"
    permission_map = {"list": "payslips.view", "retrieve": "payslips.view",
                      "pdf": "payslips.view"}

    def get_queryset(self) -> Any:
        qs = PayrollLine.objects.select_related("employee", "run").filter(
            status="ok", run__status__in=PayrollRun.FINAL).order_by("-run__period_start")
        if getattr(self, "swagger_fake_view", False):
            return qs.none()
        return qs.filter(employee__in=reachable(self.request, "payslips.view"))

    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        qs = self.get_queryset()
        if request.query_params.get("year"):
            qs = qs.filter(run__period_start__year=request.query_params["year"])
        page = self.paginate_queryset(qs)
        data = [{"uuid": str(ln.uuid), "payslip_number": ln.payslip_number,
                 "employee": str(ln.employee.uuid), "employee_name": ln.employee.full_name,
                 "period": f"{ln.run.period_start:%Y-%m}", "pay_date": ln.run.pay_date,
                 "gross": str(ln.gross), "net": str(ln.net)} for ln in page]
        return self.get_paginated_response(data)

    def retrieve(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        ln = self.get_object()
        return Response({"uuid": str(ln.uuid), "payslip_number": ln.payslip_number,
                         "employee": str(ln.employee.uuid), "employee_name": ln.employee.full_name,
                         "period": f"{ln.run.period_start:%Y-%m}", "pay_date": ln.run.pay_date,
                         "items": ln.items, "gross": str(ln.gross),
                         "total_deductions": str(ln.total_deductions), "net": str(ln.net),
                         "employer_contributions": str(ln.employer_cost - ln.gross),
                         "year_to_date": {k: str(v) for k, v in ytd_summary(ln).items()}})

    @action(detail=True, methods=["get"])
    def pdf(self, request: Request, uuid: str | None = None) -> HttpResponse:
        ln = self.get_object()
        resp = HttpResponse(render_pdf(ln), content_type="application/pdf")
        resp["Content-Disposition"] = f'attachment; filename="payslip-{ln.payslip_number}.pdf"'
        return resp


# --------------------------------------------------------------------------- previews


def _month(request: Request) -> tuple[int, int]:
    today = timezone.localdate()
    try:
        return (int(request.query_params.get("year", today.year)),
                int(request.query_params.get("month", today.month)))
    except ValueError:
        raise InvalidInput("year and month must be numbers") from None


@extend_schema(responses=OpenApiTypes.OBJECT)
class PreviewView(CompanyAPIView):
    """One person's pay for a month, worked out now and not saved:
    ``?employee=<uuid>&year=2026&month=3``. Use it to test a structure."""

    feature_required = "payroll"
    permission_map = {"get": "payroll.view"}

    def get(self, request: Request) -> Response:
        emp = Employee.objects.filter(uuid=request.query_params.get("employee")).first()
        if emp is None:
            raise NotFound()
        year, month = _month(request)
        return Response(engine.preview(emp, year, month))


@extend_schema(responses=OpenApiTypes.OBJECT)
class EarnedToDateView(CompanyAPIView):
    """What someone has earned so far this month (an estimate until payroll is approved).
    Without ``employee``: your own."""

    feature_required = "payroll.earned_to_date"
    permission_map = {"get": None}

    def get(self, request: Request) -> Response:
        wanted = request.query_params.get("employee")
        if wanted:
            emp = reachable(request, "payroll.view").filter(uuid=wanted).first() \
                if perms.has_perm(request.membership, "payroll.view") else None
        else:
            emp = Employee.objects.filter(user=request.user).first()
        if emp is None:
            raise NotFound()
        today = timezone.localdate()
        result = engine.preview(emp, today.year, today.month, as_of=today)
        keep = ("employee", "period_start", "as_of", "gross", "net", "items", "error")
        return Response({k: result[k] for k in keep if k in result} | {"estimate": True})
