from __future__ import annotations

import json
import logging
from typing import Any

from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.services import log_action
from apps.core.api import CompanyAPIView, CompanyViewSet, actor
from apps.core.exceptions import NotAllowed
from apps.core.serializers import CompanyRelatedField
from apps.features import services as features
from apps.payroll.models import PayrollRun
from apps.tenants import context
from apps.tenants.models import Company

from . import monnify, services
from .models import FILE_FIELDS, BankFileFormat, PaymentBatch, PaymentItem, ProviderAccount

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- bank file formats


class BankFileFormatSerializer(serializers.ModelSerializer):
    class Meta:
        model = BankFileFormat
        fields = ["uuid", "name", "file_type", "include_header", "columns", "amount_format",
                  "date_format", "is_default"]
        read_only_fields = ["uuid"]

    def validate_columns(self, value: Any) -> Any:
        return services.validate_columns(value)


class FormatViewSet(CompanyViewSet):
    """Bulk-payment layouts matching each bank's template. Columns take a ``field`` (see
    ``/fields/``) or a fixed ``value``. Without a format, the standard layout is used."""

    serializer_class = BankFileFormatSerializer
    feature_required = "payments.bank_file"
    permission_map = {"list": "payments.view", "retrieve": "payments.view",
                      "create": "payments.manage", "partial_update": "payments.manage",
                      "destroy": "payments.manage", "fields": "payments.view"}

    def get_queryset(self) -> Any:
        return BankFileFormat.objects.all()

    def perform_save(self, serializer: Any) -> None:
        obj = serializer.save()
        if obj.is_default:
            BankFileFormat.objects.exclude(pk=obj.pk).update(is_default=False)

    perform_create = perform_update = perform_save

    @action(detail=False, methods=["get"])
    def fields(self, request: Request) -> Response:
        return Response({"fields": FILE_FIELDS, "standard_columns": services.STANDARD_COLUMNS})


# --------------------------------------------------------------------------- provider account


class ProviderAccountSerializer(serializers.ModelSerializer):
    api_key = serializers.CharField(write_only=True)
    secret_key = serializers.CharField(write_only=True)
    api_key_hint = serializers.SerializerMethodField()

    class Meta:
        model = ProviderAccount
        fields = ["uuid", "provider", "environment", "api_key", "secret_key", "api_key_hint",
                  "contract_code", "source_account_number", "is_active", "verified_at",
                  "last_error"]
        read_only_fields = ["uuid", "provider", "verified_at", "last_error"]

    def get_api_key_hint(self, obj: ProviderAccount) -> str:
        return f"****{obj.api_key[-4:]}" if obj.api_key else ""


class ConnectionView(CompanyAPIView):
    """The company's own Monnify account. ``PUT`` saves the keys (stored encrypted, never shown
    again) and tests them; ``DELETE`` disconnects. WorkNexa never holds the money."""

    serializer_class = ProviderAccountSerializer
    feature_required = "payments.monnify"
    permission_map = {"get": "payments.view", "put": "payments.connect",
                      "delete": "payments.connect"}

    def get(self, request: Request) -> Response:
        acct = ProviderAccount.objects.filter(provider="monnify").first()
        return Response(ProviderAccountSerializer(acct).data if acct else None)

    def put(self, request: Request) -> Response:
        acct = ProviderAccount.objects.filter(provider="monnify").first()
        s = ProviderAccountSerializer(acct, data=request.data)
        s.is_valid(raise_exception=True)
        acct = s.save(provider="monnify", connected_by=actor(request), verified_at=None)
        try:
            monnify.MonnifyClient(acct).check()
        except monnify.MonnifyError as exc:
            acct.last_error = exc.message[:255]
        else:
            from django.utils import timezone

            acct.verified_at, acct.last_error = timezone.now(), ""
        acct.save(update_fields=["verified_at", "last_error", "updated_at"])
        log_action("payments.provider_connected", actor=actor(request), target=acct,
                   changes={"environment": acct.environment, "ok": not acct.last_error})
        return Response(ProviderAccountSerializer(acct).data)

    def delete(self, request: Request) -> Response:
        acct = ProviderAccount.objects.filter(provider="monnify").first()
        if acct:
            if PaymentBatch.objects.filter(method="monnify", status__in=(
                    "awaiting_approval", "ready", "awaiting_otp", "sent")).exists():
                raise NotAllowed("Finish open Monnify batches first", code="open_batch")
            log_action("payments.provider_disconnected", actor=actor(request), target=acct)
            acct.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class VerifyAccountsSerializer(serializers.Serializer):
    employees = serializers.ListField(child=serializers.UUIDField(), required=False)


class VerifyAccountsView(CompanyAPIView):
    """Name enquiry for primary bank accounts through the company's Monnify account."""

    serializer_class = VerifyAccountsSerializer
    feature_required = "payments.monnify"
    permission_map = {"post": "payments.manage"}

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def post(self, request: Request) -> Response:
        from apps.employees.models import Employee

        s = VerifyAccountsSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        ids = None
        if s.validated_data.get("employees"):
            ids = list(Employee.objects.filter(uuid__in=s.validated_data["employees"])
                       .values_list("pk", flat=True))
        return Response({"results": services.verify_accounts(by=actor(request),
                                                             employee_ids=ids)})


# --------------------------------------------------------------------------- batches


class PaymentItemSerializer(serializers.ModelSerializer):
    employee = serializers.UUIDField(source="employee.uuid", read_only=True)
    employee_number = serializers.CharField(source="employee.employee_number", read_only=True)
    employee_name = serializers.CharField(source="employee.full_name", read_only=True)
    account = serializers.CharField(source="masked_account", read_only=True)

    class Meta:
        model = PaymentItem
        fields = ["uuid", "employee", "employee_number", "employee_name", "amount", "bank_code",
                  "bank_name", "account", "account_name", "reference", "status",
                  "failure_reason", "provider_reference", "paid_at"]
        read_only_fields = fields


class PaymentBatchSerializer(serializers.ModelSerializer):
    run = CompanyRelatedField(PayrollRun)
    file_format = CompanyRelatedField(BankFileFormat, required=False, allow_null=True)

    class Meta:
        model = PaymentBatch
        fields = ["uuid", "run", "method", "status", "reference", "narration", "total", "count",
                  "warnings", "file_format", "downloads", "provider_status",
                  "provider_message", "sent_at", "completed_at", "created_at"]
        read_only_fields = ["uuid", "status", "reference", "narration", "total", "count",
                            "warnings", "downloads", "provider_status", "provider_message",
                            "sent_at", "completed_at", "created_at"]


class PaymentNoteSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, default="")


class PaymentOtpSerializer(serializers.Serializer):
    otp = serializers.CharField(max_length=10)


class PaymentResultSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=["paid", "failed", "reversed"])
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class BatchViewSet(CompanyViewSet):
    """Paying an approved payroll. ``POST {"run": uuid, "method": "bank_file"}`` takes everyone
    not yet paid. Bank file: ``file/`` to download, then results by ``mark-paid/``, per item,
    or the ``payment_results`` template. Monnify: ``release/`` (the company's ``payment``
    approval chain), ``authorize/`` with Monnify's OTP, then results arrive by themselves."""

    serializer_class = PaymentBatchSerializer
    feature_required = "payroll"
    http_method_names = ["get", "post", "head", "options"]
    filterset_fields = ["status", "method"]
    permission_map = {"list": "payments.view", "retrieve": "payments.view",
                      "create": "payments.manage", "file": "payments.manage",
                      "mark_paid": "payments.manage", "cancel": "payments.manage",
                      "release": "payments.manage", "send": "payments.manage",
                      "authorize": "payments.manage", "resend_otp": "payments.manage",
                      "refresh": "payments.manage", "items": "payments.view",
                      "item_result": "payments.manage"}

    def get_queryset(self) -> Any:
        qs = PaymentBatch.objects.select_related("run")
        run = self.request.query_params.get("run") if self.request else None
        return qs.filter(run__uuid=run) if run else qs

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        fmt = d.get("file_format") or BankFileFormat.objects.filter(is_default=True).first()
        batch = services.prepare_batch(d["run"], d["method"], by=actor(request),
                                       file_format=fmt if d["method"] == "bank_file" else None)
        return Response(self.get_serializer(batch).data, status=status.HTTP_201_CREATED)

    def _batch(self) -> PaymentBatch:
        return self.get_object()

    @action(detail=True, methods=["get"])
    def file(self, request: Request, uuid: str | None = None) -> HttpResponse:
        content, name, mime = services.bank_file(self._batch(), by=actor(request))
        resp = HttpResponse(content, content_type=mime)
        resp["Content-Disposition"] = f'attachment; filename="{name}"'
        return resp

    @action(detail=True, methods=["post"], url_path="mark-paid",
            serializer_class=PaymentNoteSerializer)
    def mark_paid(self, request: Request, uuid: str | None = None) -> Response:
        s = PaymentNoteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        b = services.mark_all_paid(self._batch(), by=actor(request), note=s.validated_data["note"])
        return Response(PaymentBatchSerializer(b).data)

    @action(detail=True, methods=["post"], serializer_class=PaymentNoteSerializer)
    def cancel(self, request: Request, uuid: str | None = None) -> Response:
        s = PaymentNoteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        b = services.cancel_batch(self._batch(), by=actor(request), note=s.validated_data["note"])
        return Response(PaymentBatchSerializer(b).data)

    @action(detail=True, methods=["post"])
    def release(self, request: Request, uuid: str | None = None) -> Response:
        services.request_release(self._batch(), by=actor(request))
        return Response(PaymentBatchSerializer(self._batch()).data)

    @action(detail=True, methods=["post"])
    def send(self, request: Request, uuid: str | None = None) -> Response:
        """Retry sending an approved batch that did not reach Monnify."""
        b = services.send_to_monnify(self._batch(), by=actor(request))
        return Response(PaymentBatchSerializer(b).data)

    @action(detail=True, methods=["post"], serializer_class=PaymentOtpSerializer)
    def authorize(self, request: Request, uuid: str | None = None) -> Response:
        s = PaymentOtpSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        b = services.authorize(self._batch(), s.validated_data["otp"], by=actor(request))
        return Response(PaymentBatchSerializer(b).data)

    @action(detail=True, methods=["post"], url_path="resend-otp")
    def resend_otp(self, request: Request, uuid: str | None = None) -> Response:
        services.resend_otp(self._batch(), by=actor(request))
        return Response({"sent": True})

    @action(detail=True, methods=["post"])
    def refresh(self, request: Request, uuid: str | None = None) -> Response:
        b = services.refresh_from_monnify(self._batch(), by=actor(request))
        return Response(PaymentBatchSerializer(b).data)

    @action(detail=True, methods=["get"], serializer_class=PaymentItemSerializer)
    def items(self, request: Request, uuid: str | None = None) -> Response:
        qs = self._batch().items.select_related("employee")
        if request.query_params.get("status"):
            qs = qs.filter(status=request.query_params["status"])
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(PaymentItemSerializer(page, many=True).data)

    @action(detail=True, methods=["post"], url_path=r"items/(?P<reference>[A-Z0-9-]+)/result",
            serializer_class=PaymentResultSerializer)
    def item_result(self, request: Request, uuid: str | None = None,
                    reference: str = "") -> Response:
        """One payment's outcome from the bank (bank-file batches)."""
        batch = self._batch()
        if batch.method != PaymentBatch.Method.BANK_FILE:
            raise NotAllowed("Provider batches are updated by the provider", code="wrong_method")
        item = batch.items.filter(reference=reference).first()
        if item is None:
            from rest_framework.exceptions import NotFound

            raise NotFound()
        s = PaymentResultSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.record_result(item, s.validated_data["status"], by=actor(request),
                               reason=s.validated_data["reason"])
        services.refresh_batch_status(batch, by=actor(request))
        item.refresh_from_db()
        return Response(PaymentItemSerializer(item).data)


class RunPaymentsView(CompanyAPIView):
    """How much of a payroll is paid: ``?run=<uuid>``."""

    feature_required = "payroll"
    permission_map = {"get": "payments.view"}

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request: Request) -> Response:
        run = PayrollRun.objects.filter(uuid=request.query_params.get("run")).first()
        if run is None:
            from rest_framework.exceptions import NotFound

            raise NotFound()
        return Response(services.summary(run))


# --------------------------------------------------------------------------- webhook


class MonnifyWebhookView(APIView):
    """Monnify posts disbursement events here, one URL per company:
    ``/api/payments/webhooks/monnify/<company uuid>/``. Signed events (HMAC-SHA512 with the
    company's secret key) are applied; anything else only triggers a status check."""

    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]
    throttle_classes: list[Any] = []

    @extend_schema(request=OpenApiTypes.OBJECT, responses=OpenApiTypes.OBJECT)
    def post(self, request: Request, company: str) -> Response:
        raw = request.body
        company_obj = Company.objects.filter(uuid=company).first()
        if company_obj is None:
            return Response({"ok": False}, status=status.HTTP_404_NOT_FOUND)
        with context.tenant_context(company_obj):
            acct = ProviderAccount.objects.filter(provider="monnify").first()
            if acct is None or not features.is_enabled("payments.monnify"):
                return Response({"ok": False}, status=status.HTTP_404_NOT_FOUND)
            signature = request.headers.get("monnify-signature", "")
            signed = monnify.valid_signature(acct.secret_key, raw, signature)
            if signature and not signed:
                log.warning("Rejected Monnify webhook with a bad signature for %s", company)
                return Response({"ok": False}, status=status.HTTP_401_UNAUTHORIZED)
            try:
                payload = json.loads(raw or b"{}")
            except ValueError:
                return Response({"ok": False}, status=status.HTTP_400_BAD_REQUEST)
            result = services.handle_webhook(acct, payload, signed=signed)
        return Response({"ok": True, "result": result})
