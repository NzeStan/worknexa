"""DRF permission classes: company permissions and feature switches."""

from __future__ import annotations

from typing import Any

from rest_framework.permissions import BasePermission

from apps.features import services as feature_services

from . import services


class CompanyPermission(BasePermission):
    """Checks the view's ``permission_map`` (action -> code) or ``required_permission``.

    Fails closed: an action missing from the map is refused. Map an action to ``None`` to
    allow any active member (the service then checks ownership or eligibility itself).
    Reads use any scope; writes default to company-wide unless the view sets
    ``scoped_writes = True`` and checks reach itself.
    """

    message = "You do not have permission for this action"

    def has_permission(self, request: Any, view: Any) -> bool:
        membership = getattr(request, "membership", None)
        if membership is None:
            return False
        action = getattr(view, "action", None) or request.method.lower()
        mapping = getattr(view, "permission_map", {}) or {}
        if action in mapping:
            code = mapping[action]
        else:
            code = getattr(view, "required_permission", None)
            if code is None:
                return False  # undeclared action: fail closed
        if code is None:
            return True
        if request.method in ("GET", "HEAD", "OPTIONS") or getattr(view, "scoped_writes", False):
            return services.has_perm(membership, code)
        return services.has_company_perm(membership, code)


class FeatureEnabled(BasePermission):
    """Refuses the request when the view's ``feature_required`` is off for the company."""

    message = "This feature is not switched on for your company"

    def has_permission(self, request: Any, view: Any) -> bool:
        key = getattr(view, "feature_required", None)
        if not key:
            return True
        return feature_services.is_enabled(key, request.company)
