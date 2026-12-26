"""Access to the attendance package's API through WorkNexa roles and feature switches.

The package's own permission checks (Django staff and model permissions) are replaced by:

* the company must have the right feature switched on (``attendance``, and
  ``attendance.fingerprint`` for devices and enrollment, ``attendance.adjustments`` for
  adjustments and imports);
* the member must hold the matching WorkNexa permission company-wide.

The package also asks for Django model permissions on sensitive actions (e.g. reading biometric
template data); :class:`AttendancePermissionBackend` answers those from the same WorkNexa
permissions, for the company of the current request only.
"""

from __future__ import annotations

from typing import Any

from rest_framework.permissions import SAFE_METHODS, BasePermission

from apps.features.services import is_enabled
from apps.permissions.services import has_company_perm
from apps.tenants import context

DEVICE_AREAS = {"devices", "device_groups", "commands", "enrollment_agents", "webhooks",
                "webhook_deliveries", "device_events"}
BIOMETRIC_AREAS = {"templates", "consents", "enrollment_sessions", "enrollees"}
ADJUSTMENT_AREAS = {"attendance_adjustments", "attendance_imports"}
DECISIONS = {"approve", "reject", "cancel"}


def required(basename: str, action: str | None, method: str) -> tuple[str, str]:
    """(feature, permission) needed for a call to the package API."""
    safe = method in SAFE_METHODS
    if basename in DEVICE_AREAS:
        return "attendance.fingerprint", "attendance.view" if safe else "attendance.devices"
    if basename in BIOMETRIC_AREAS:
        return "attendance.fingerprint", "attendance.view" if safe else "attendance.biometrics"
    if basename in ADJUSTMENT_AREAS:
        if basename == "attendance_adjustments" and action in DECISIONS:
            return "attendance.adjustments", "attendance.view"  # approval backend decides
        return "attendance.adjustments", "attendance.view" if safe else "attendance.manage"
    if basename == "attendance_periods" and not safe:
        return "attendance", "attendance.lock"
    return "attendance", "attendance.view" if safe else "attendance.manage"


class AttendanceAccess(BasePermission):
    message = "You do not have access to this attendance function"

    def has_permission(self, request: Any, view: Any) -> bool:
        membership = getattr(request, "membership", None)
        company = getattr(request, "company", None)
        if membership is None or company is None:
            return False
        basename = getattr(view, "basename", "") or getattr(view, "worknexa_area", "")
        feature, code = required(basename, getattr(view, "action", None), request.method)
        if not is_enabled(feature, company):
            self.message = f"Switch on '{feature}' to use this"
            return False
        return has_company_perm(membership, code)


PERM_MAP = {
    "view_template_data": "attendance.biometrics",
    "approve_attendanceadjustment": "attendance.approve",
    "reject_attendanceadjustment": "attendance.approve",
    "cancel_attendanceadjustment": "attendance.approve",
}
MODEL_AREAS = {
    "device": "attendance.devices", "devicegroup": "attendance.devices",
    "devicecommand": "attendance.devices", "enrollmentagent": "attendance.devices",
    "webhookendpoint": "attendance.devices", "fingerprinttemplate": "attendance.biometrics",
    "consentrecord": "attendance.biometrics", "enrollee": "attendance.biometrics",
    "enrollmentsession": "attendance.biometrics", "attendanceperiod": "attendance.lock",
}


def worknexa_code(perm: str) -> str | None:
    app, _, codename = perm.partition(".")
    if app != "fingerprint_attendance":
        return None
    if codename in PERM_MAP:
        return PERM_MAP[codename]
    verb, _, model = codename.partition("_")
    if verb == "view":
        return "attendance.view"
    return MODEL_AREAS.get(model, "attendance.manage")


class AttendancePermissionBackend:
    """Django auth backend: package model permissions from WorkNexa roles."""

    def authenticate(self, request: Any, **kwargs: Any) -> None:
        return None

    def has_perm(self, user_obj: Any, perm: str, obj: Any = None) -> bool:
        code = worknexa_code(perm)
        company_id = context.current_company_id()
        if code is None or company_id is None or not getattr(user_obj, "is_active", False):
            return False
        from apps.accounts.models import Membership

        membership = Membership.objects.filter(user=user_obj, company_id=company_id,
                                               is_active=True).first()
        return bool(membership and has_company_perm(membership, code))

    def has_module_perms(self, user_obj: Any, app_label: str) -> bool:
        return False
