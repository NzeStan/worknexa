"""Domain errors and the API exception handler.

Services raise these; the handler turns them into consistent JSON:
``{"error": {"code": "...", "message": "...", "details": {...}}}``.
"""

from __future__ import annotations

from typing import Any

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler


class DomainError(Exception):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "invalid"

    def __init__(self, message: str, *, code: str | None = None,
                 details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.default_code
        self.details = details or {}


class InvalidInput(DomainError):
    default_code = "invalid_input"


class NotAllowed(DomainError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "not_allowed"


class PermissionRequired(DomainError):
    status_code = status.HTTP_403_FORBIDDEN
    default_code = "permission_denied"


class FeatureDisabled(DomainError):
    status_code = status.HTTP_403_FORBIDDEN
    default_code = "feature_disabled"


class TenantContextMissing(DomainError):
    """Raised when company-owned data is touched without a company context. Fails closed."""

    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_code = "tenant_context_missing"


def exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    if isinstance(exc, DomainError):
        return Response(
            {"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
            status=exc.status_code,
        )
    if isinstance(exc, DjangoValidationError):
        detail = (exc.message_dict if hasattr(exc, "error_dict")
                  else {"non_field_errors": exc.messages})
        return Response(
            {"error": {"code": "invalid_input", "message": "Validation failed", "details": detail}},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if isinstance(exc, DjangoPermissionDenied):
        return Response(
            {"error": {"code": "permission_denied", "message": str(exc) or "Not allowed",
                       "details": {}}},
            status=status.HTTP_403_FORBIDDEN,
        )
    response = drf_exception_handler(exc, context)
    if response is not None and isinstance(response.data, dict) and "error" not in response.data:
        code = getattr(exc, "default_code", "error")
        message = response.data.get("detail", "Request failed")
        details = {k: v for k, v in response.data.items() if k != "detail"}
        response.data = {"error": {"code": code, "message": str(message), "details": details}}
    return response
