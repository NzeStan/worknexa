"""DRF plumbing that puts each authenticated request inside exactly one company."""

from __future__ import annotations

from typing import Any

from rest_framework import exceptions
from rest_framework.request import Request
from rest_framework.response import Response

from . import context
from .models import Company

HEADER = "HTTP_X_COMPANY_ID"


def resolve_membership(request: Request) -> Any:
    """The active membership the request acts through.

    The ``X-Company-ID`` header (company UUID or slug) chooses among the user's companies;
    it may be omitted when the user belongs to exactly one.
    """
    from apps.accounts.models import Membership

    user = request.user
    if not user or not user.is_authenticated:
        raise exceptions.NotAuthenticated()
    memberships = Membership.objects.select_related("company").filter(
        user=user, is_active=True
    ).exclude(company__status=Company.Status.SUSPENDED)
    wanted = request.META.get(HEADER, "").strip()
    if wanted:
        lookup = {"company__slug": wanted}
        if len(wanted) == 36:
            lookup = {"company__uuid": wanted}
        membership = memberships.filter(**lookup).first()
        if membership is None:
            raise exceptions.PermissionDenied("You are not a member of that company")
        return membership
    count = memberships.count()
    if count == 1:
        return memberships.first()
    if count == 0:
        raise exceptions.PermissionDenied("You do not belong to any active company")
    raise exceptions.ParseError("Send the X-Company-ID header to choose a company")


class CompanyScopedMixin:
    """Mix into any APIView/ViewSet whose data belongs to one company.

    Sets ``request.membership`` and ``request.company`` and enters the tenant context for the
    rest of the request, so managers and RLS see only that company.
    """

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        self._tenant_token = None
        self.perform_authentication(request)  # type: ignore[attr-defined]
        if request.user and request.user.is_authenticated:
            membership = resolve_membership(request)
            request.membership = membership  # type: ignore[attr-defined]
            request.company = membership.company  # type: ignore[attr-defined]
            self._tenant_token = context.enter_tenant(membership.company)
        super().initial(request, *args, **kwargs)  # type: ignore[misc]

    def finalize_response(self, request: Request, response: Response, *args: Any,
                          **kwargs: Any) -> Response:
        response = super().finalize_response(request, response, *args, **kwargs)  # type: ignore[misc]
        token = getattr(self, "_tenant_token", None)
        if token is not None:
            context.exit_tenant(token)
            self._tenant_token = None
        return response
