"""Keeping the attendance package in step with WorkNexa."""

from __future__ import annotations

from typing import Any

from django.db import transaction

from apps.audit.services import log_action
from apps.core.exceptions import NotAllowed

from .integration import forget_device
from .models import AttendanceIdentity, DeviceClaim, owner_key

DISPLAY_LIMIT = 24


def sync_identity(employee: Any) -> AttendanceIdentity:
    """Create or update the record the package's enrollees point to."""
    name = employee.full_name[:DISPLAY_LIMIT] or employee.employee_number
    identity, _ = AttendanceIdentity.all_objects.update_or_create(
        employee_id=employee.pk,
        defaults={"company_id": employee.company_id,
                  "employee_number": employee.employee_number,
                  "display_name": name,
                  "is_active": employee.status != employee.Status.EXITED},
    )
    return identity


def _package_device(serial_number: str) -> Any:
    from fingerprint_attendance.models import Device

    return Device.objects.filter(serial_number=serial_number).first()


@transaction.atomic
def claim_device(serial_number: str, *, company: Any, label: str = "",
                 by: Any = None) -> DeviceClaim:
    """Reserve a device serial number for the company before (or after) it connects."""
    from fingerprint_attendance import services as fpa

    serial_number = serial_number.strip().upper()
    existing = DeviceClaim.all_objects.filter(serial_number=serial_number).first()
    if existing and existing.company_id != company.pk:
        raise NotAllowed("This device is registered to another company", code="device_taken")
    claim, _ = DeviceClaim.all_objects.update_or_create(
        serial_number=serial_number,
        defaults={"company": company, "label": label, "claimed_by": by})
    forget_device(serial_number)
    device = _package_device(serial_number)
    if device is not None and device.owner_key != owner_key(company):
        fpa.set_device_owner(device, owner_key(company), by=by)
    log_action("attendance.device_claimed", company=company, actor=by,
               changes={"serial_number": serial_number})
    return claim


@transaction.atomic
def release_device(claim: DeviceClaim, *, by: Any = None) -> None:
    """Free the serial number. The device keeps its history with this company; if another
    company claims it later, the package moves it (re-approval, old people removed)."""
    serial_number, company = claim.serial_number, claim.company
    claim.delete()
    forget_device(serial_number)
    log_action("attendance.device_released", company=company, actor=by,
               changes={"serial_number": serial_number})
