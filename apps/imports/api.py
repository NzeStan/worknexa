from __future__ import annotations

from typing import Any

from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response

from apps.core.api import CompanyAPIView, CompanyGenericViewSet, actor
from apps.features import services as features

from . import services
from .files import build_csv, build_xlsx
from .models import ImportBatch
from .spec import specs

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class TemplateInfoSerializer(serializers.Serializer):
    key = serializers.CharField()
    version = serializers.IntegerField()
    title = serializers.CharField()
    description = serializers.CharField()
    columns = serializers.ListField(child=serializers.DictField())


class TemplateListView(CompanyAPIView):
    """Templates available to this company (those whose feature is switched on)."""

    serializer_class = TemplateInfoSerializer

    permission_map = {"get": "imports.run"}

    def get(self, request: Request) -> Response:
        ctx = services.make_context(actor(request))
        result = []
        for spec in specs:
            if spec.feature and not features.is_enabled(spec.feature, request.company):
                continue
            result.append({
                "key": spec.key, "version": spec.version, "title": spec.title,
                "description": spec.description,
                "columns": [{"name": c.name, "label": c.label, "kind": c.kind,
                             "required": c.required, "choices": list(c.choices),
                             "help": c.help, "example": c.example}
                            for c in spec.columns(ctx)],
            })
        return Response(result)


class TemplateDownloadView(CompanyAPIView):
    permission_map = {"get": "imports.run"}

    @extend_schema(parameters=[OpenApiParameter("file_type", str, enum=["xlsx", "csv"])],
                   responses={(200, "application/octet-stream"): OpenApiTypes.BINARY})
    def get(self, request: Request, key: str) -> HttpResponse:
        spec = services.get_spec(key)
        ctx = services.make_context(actor(request))
        # ("format" is reserved by DRF for content negotiation)
        fmt = request.query_params.get("file_type", "xlsx")
        if fmt == "csv":
            body, ctype, ext = build_csv(spec, ctx), "text/csv", "csv"
        else:
            body, ctype, ext = build_xlsx(spec, ctx), XLSX, "xlsx"
        response = HttpResponse(body, content_type=ctype)
        response["Content-Disposition"] = (
            f'attachment; filename="worknexa-{spec.key}-v{spec.version}.{ext}"')
        return response


class BatchSerializer(serializers.ModelSerializer):
    accepted_count = serializers.SerializerMethodField()
    rejected_count = serializers.SerializerMethodField()

    class Meta:
        model = ImportBatch
        fields = ["uuid", "spec_key", "spec_version", "filename", "status", "total_rows",
                  "accepted_count", "rejected_count", "accepted", "rejected", "result",
                  "created_at", "committed_at"]

    def get_accepted_count(self, obj: ImportBatch) -> int:
        return len(obj.accepted)

    def get_rejected_count(self, obj: ImportBatch) -> int:
        return len(obj.rejected)


class UploadSerializer(serializers.Serializer):
    template = serializers.CharField()
    file = serializers.FileField()


class ImportBatchViewSet(CompanyGenericViewSet):
    serializer_class = BatchSerializer

    def get_serializer_class(self) -> Any:
        return UploadSerializer if self.action == "create" else BatchSerializer
    parser_classes = [MultiPartParser, FormParser]
    permission_map = {a: "imports.run" for a in
                      ("list", "retrieve", "create", "commit", "discard", "errors")}
    filterset_fields = ["status", "spec_key"]

    def get_queryset(self) -> Any:
        return ImportBatch.objects.all()

    def create(self, request: Request) -> Response:
        """Upload a filled template: every row is checked and a preview is returned.
        Nothing is saved until you commit."""
        s = UploadSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        batch = services.preview(s.validated_data["template"], s.validated_data["file"],
                                 by=actor(request))
        return Response(BatchSerializer(batch).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def commit(self, request: Request, uuid: str | None = None) -> Response:
        batch = services.commit(self.get_object(), by=actor(request))
        return Response(BatchSerializer(batch).data)

    @action(detail=True, methods=["post"])
    def discard(self, request: Request, uuid: str | None = None) -> Response:
        batch = services.discard(self.get_object(), by=actor(request))
        return Response(BatchSerializer(batch).data)

    @extend_schema(responses={(200, "text/csv"): OpenApiTypes.BINARY})
    @action(detail=True, methods=["get"], url_path="errors.csv")
    def errors(self, request: Request, uuid: str | None = None) -> HttpResponse:
        batch = self.get_object()
        response = HttpResponse(services.errors_csv(batch), content_type="text/csv")
        response["Content-Disposition"] = (
            f'attachment; filename="worknexa-{batch.spec_key}-errors.csv"')
        return response
