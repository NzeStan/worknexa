"""WorkNexa's implementations of the package's extension points.

Configured in ``FINGERPRINT_ATTENDANCE`` (config/settings/base.py):

* ``OWNER_RESOLVER``        -> :class:`WorkNexaOwnerResolver`
* ``APPROVAL_BACKEND``      -> :class:`WorkNexaApprovalBackend`
* ``ABSENCE_PROVIDER``      -> :class:`WorkNexaAbsenceProvider`
* ``POLICY_GROUP_RESOLVER`` -> :func:`policy_group`
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date
from typing import Any

from django.core.cache import cache
from fingerprint_attendance.approvals import BaseApprovalBackend
from fingerprint_attendance.calendar.absences import BaseAbsenceProvider
from fingerprint_attendance.owners import ALL_OWNERS, BaseOwnerResolver

from apps.tenants import context
from apps.tenants.models import Company

DEVICE_CACHE = "worknexa:device-owner:{}"
DEVICE_CACHE_SECONDS = 300
REQUEST_TYPE = "attendance_adjustment"


def company_for_owner(owner_key: str | None) -> Company | None:
    if not owner_key:
        return None
    return Company.objects.filter(uuid=owner_key).first()


# --------------------------------------------------------------------------- owners


class WorkNexaOwnerResolver(BaseOwnerResolver):
    """Owner key = company UUID."""

    def for_device(self, serial_number: str) -> str | None:
        key = DEVICE_CACHE.format(serial_number)
        cached = cache.get(key)
        if cached is not None:
            return cached or None
        from .models import DeviceClaim

        claim = (DeviceClaim.all_objects.select_related("company")
                 .filter(serial_number=serial_number).first())
        owner = str(claim.company.uuid) if claim else ""
        cache.set(key, owner, DEVICE_CACHE_SECONDS)
        return owner or None

    def for_enrollee(self, enrollee: Any) -> str | None:
        identity = enrollee.employee
        company = Company.objects.filter(pk=identity.company_id).only("uuid").first()
        return str(company.uuid) if company else None

    def for_request(self, request: Any) -> Any:
        """The company the request acts for, or nothing if attendance is switched off."""
        from apps.features.services import is_enabled

        company = getattr(request, "company", None)
        if company is None:
            user = getattr(request, "user", None)
            if user is not None and getattr(user, "is_superuser", False):
                return ALL_OWNERS  # platform staff outside any company
            return None
        if not is_enabled("attendance", company):
            return None
        return str(company.uuid)


def forget_device(serial_number: str) -> None:
    cache.delete(DEVICE_CACHE.format(serial_number))


# --------------------------------------------------------------------------- approvals


class WorkNexaApprovalBackend(BaseApprovalBackend):
    """Adjustments follow the company's own approval chain when it has one for
    ``attendance_adjustment``; otherwise anyone with ``attendance.approve`` may decide.
    Nobody decides their own request."""

    def _company(self, adjustment: Any) -> Company | None:
        return company_for_owner(adjustment.owner_key)

    def submitted(self, adjustment: Any) -> None:
        from apps.approvals import services as approvals

        company = self._company(adjustment)
        if company is None:
            return
        with context.tenant_context(company):
            if approvals.active_chain(REQUEST_TYPE) is None:
                return  # decided directly by permission
            approvals.submit(adjustment, REQUEST_TYPE, by=adjustment.requested_by,
                             title=_title(adjustment))

    def _allowed(self, adjustment: Any, by: Any) -> bool:
        from apps.accounts.models import Membership
        from apps.permissions.services import has_company_perm

        company = self._company(adjustment)
        if company is None or by is None or not getattr(by, "is_authenticated", False):
            return False
        if adjustment.requested_by_id and adjustment.requested_by_id == by.pk:
            return False
        with context.tenant_context(company):
            from apps.approvals.services import active_chain

            if active_chain(REQUEST_TYPE) is not None:
                return False  # the company decides adjustments through its approval chain
            membership = Membership.objects.filter(user=by, company=company,
                                                   is_active=True).first()
            return bool(membership and has_company_perm(membership, "attendance.approve"))

    def can_approve(self, adjustment: Any, by: Any) -> bool:
        return self._allowed(adjustment, by)

    def can_reject(self, adjustment: Any, by: Any) -> bool:
        return self._allowed(adjustment, by)

    def can_cancel(self, adjustment: Any, by: Any) -> bool:
        own = (adjustment.status == "pending" and by is not None
               and adjustment.requested_by_id == getattr(by, "pk", None))
        return bool(own) or self._allowed(adjustment, by)


def _title(adjustment: Any) -> str:
    who = getattr(adjustment.enrollee.employee, "display_name", "")
    end = f" to {adjustment.end_date}" if adjustment.end_date != adjustment.start_date else ""
    return f"{adjustment.adjustment_type.replace('_', ' ').title()}: {who}, " \
           f"{adjustment.start_date}{end}"


def on_approval_decided(sender: Any, request: Any, status: str, **kwargs: Any) -> None:
    """Apply a chain's final decision to the adjustment."""
    if request.request_type != REQUEST_TYPE:
        return
    from fingerprint_attendance import services as fpa
    from fingerprint_attendance.models import AttendanceAdjustment

    adjustment = AttendanceAdjustment.objects.filter(pk=request.object_id).first()
    if adjustment is None or adjustment.status != "pending":
        return
    # Runs after commit, when the request's company context may already have ended.
    with context.tenant_context(request.company_id):
        last = request.actions.order_by("-created_at", "-id").first()
        by, note = (last.actor, last.note) if last else (None, "")
        if status == "approved":
            fpa.approve(adjustment, by=by, note=note, force=True)
        elif status == "rejected":
            fpa.reject(adjustment, by=by, note=note, force=True)
        elif status == "cancelled":
            fpa.cancel(adjustment, by=by, note=note, force=True)


# --------------------------------------------------------------------------- absences

#: Callables ``(employee, start, end) -> iterable of AbsenceInfo/dicts``. The leave module
#: (Step 3) registers itself here; nothing else needs to change.
absence_sources: list[Callable[[Any, date, date], Iterable[Any]]] = []


class WorkNexaAbsenceProvider(BaseAbsenceProvider):
    def get_absences(self, employee: Any, start: date, end: date) -> Iterable[Any]:
        if not absence_sources:
            return []
        result: list[Any] = []
        with context.tenant_context(employee.company_id):
            for source in absence_sources:
                result.extend(source(employee.employee, start, end))
        return result


# --------------------------------------------------------------------------- policy groups


def policy_group(enrollee: Any, work_date: date) -> str | None:
    """The attendance policy group of a person on a date: ``pay_group:<key>`` from their
    WorkNexa job record, so each pay group can have its own attendance policy."""
    from apps.employees.services import current_assignment

    identity = enrollee.employee
    with context.tenant_context(identity.company_id):
        assignment = current_assignment(identity.employee, work_date)
    if assignment and assignment.pay_group:
        return f"pay_group:{assignment.pay_group}"
    return None
