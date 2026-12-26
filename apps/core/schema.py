"""OpenAPI generation. Company-scoped querysets fail closed without a company, so the schema is
built in platform context (querysets are only inspected for their model, never evaluated)."""

from typing import Any

from drf_spectacular.generators import SchemaGenerator

from apps.tenants.context import platform_context


class TenantSafeSchemaGenerator(SchemaGenerator):
    def get_schema(self, request: Any = None, public: bool = False) -> Any:
        with platform_context():
            return super().get_schema(request=request, public=public)
