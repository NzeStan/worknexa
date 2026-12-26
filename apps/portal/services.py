"""Employee portal: one's own overview, and changes that go through the company's approvals."""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.audit.services import log_action
from apps.configuration import services as config
from apps.core.exceptions import InvalidInput, NotAllowed
from apps.employees.models import BankAccount, CustomFieldDefinition, Employee
from apps.employees.services import clean_custom_fields, current_assignment
from apps.features import services as features
from apps.tenants import context

from .models import ChangeRequest

PROFILE_TYPE, BANK_TYPE = "profile_change", "bank_change"


def employee_for(user: Any) -> Employee:
    emp = Employee.objects.filter(user=user).first()
    if emp is None:
        raise NotAllowed("Your account is not linked to an employee record; ask HR",
                         code="no_employee_record")
    return emp


# --------------------------------------------------------------------------- overview


def overview(employee: Employee) -> dict[str, Any]:
    """Everything an employee can see about themselves, by the features the company uses."""
    a = current_assignment(employee)
    sections: dict[str, Any] = {}
    visible = {d.key: d.label for d in CustomFieldDefinition.objects.filter(
        is_active=True, visible_to_employee=True)}
    editable = list(CustomFieldDefinition.objects.filter(
        is_active=True, editable_by_employee=True).values_list("key", flat=True))
    sections["profile"] = {
        "employee_number": employee.employee_number, "first_name": employee.first_name,
        "last_name": employee.last_name, "other_names": employee.other_names,
        "email": employee.email, "phone": employee.phone, "hire_date": employee.hire_date,
        "department": a.department.name if a and a.department else None,
        "designation": a.designation.name if a and a.designation else None,
        "location": a.location.name if a and a.location else None,
        "supervisor": a.supervisor.full_name if a and a.supervisor else None,
        "custom_fields": [{"key": k, "label": label, "value": employee.custom_fields.get(k)}
                          for k, label in visible.items()],
        "editable": [*config.resolve("portal.self_editable_fields"),
                     *[f"custom:{k}" for k in editable]],
    }
    bank = BankAccount.objects.filter(employee=employee, is_primary=True).first()
    sections["bank_account"] = None if bank is None else {
        "bank_name": bank.bank_name, "account": bank.masked_number,
        "account_name": bank.account_name, "verified": bank.verified_at is not None}
    sections["pending_changes"] = ChangeRequest.objects.filter(
        employee=employee, status="pending").count()
    if features.is_enabled("leave"):
        from apps.leave import services as leave
        from apps.leave.models import LeaveRequest, LeaveType

        sections["leave"] = {
            "balances": [leave.balance(employee, t).as_dict()
                         for t in LeaveType.objects.filter(is_active=True)],
            "pending_requests": LeaveRequest.objects.filter(employee=employee,
                                                           status="pending").count()}
    if features.is_enabled("payroll.payslips"):
        from apps.payroll.models import PayrollLine, PayrollRun

        sections["payslips"] = [
            {"uuid": str(ln.uuid), "period": f"{ln.run.period_start:%Y-%m}",
             "net": str(ln.net), "pay_date": ln.run.pay_date}
            for ln in PayrollLine.objects.filter(employee=employee, status="ok",
                                                 run__status__in=PayrollRun.FINAL)
            .select_related("run").order_by("-run__period_start")[:3]]
    if features.is_enabled("payroll.earned_to_date"):
        from apps.payroll.engine import preview

        today = timezone.localdate()
        p = preview(employee, today.year, today.month, as_of=today)
        sections["earned_to_date"] = {"gross": p.get("gross"), "net": p.get("net"),
                                      "as_of": today, "estimate": True}
    if features.is_enabled("attendance"):
        today = timezone.localdate()
        sections["attendance_this_month"] = attendance_summary(
            employee, today.replace(day=1), today)
    from apps.notifications.models import Notification

    if employee.user_id:
        sections["unread_notifications"] = Notification.objects.filter(
            user_id=employee.user_id, channel="in_app", read_at__isnull=True).count()
    sections["grievances"] = features.is_enabled("portal.grievances")
    return sections


def attendance_days(employee: Employee, start: date, end: date) -> list[dict[str, Any]]:
    from fingerprint_attendance.models import AttendanceDay

    days = AttendanceDay.objects.filter(enrollee__employee__employee_id=employee.pk,
                                        work_date__range=(start, end)).order_by("work_date")
    return [{"date": d.work_date, "status": d.status, "first_in": d.first_in,
             "last_out": d.last_out, "worked_minutes": d.worked_minutes,
             "late_minutes": d.late_minutes, "credit": d.credit,
             "absence_type": d.absence_type or None, "day_label": d.day_label or None}
            for d in days]


def attendance_summary(employee: Employee, start: date, end: date) -> dict[str, Any]:
    days = attendance_days(employee, start, end)
    statuses: dict[str, int] = {}
    for d in days:
        statuses[d["status"]] = statuses.get(d["status"], 0) + 1
    return {"from": start, "to": end, "days": len(days), "by_status": statuses,
            "credit": str(sum((d["credit"] or Decimal(0)) for d in days)),
            "late_minutes": sum(d["late_minutes"] or 0 for d in days)}


# --------------------------------------------------------------------------- changes


def _allowed_fields() -> tuple[set[str], set[str]]:
    plain = set(config.resolve("portal.self_editable_fields"))
    custom = set(CustomFieldDefinition.objects.filter(
        is_active=True, editable_by_employee=True).values_list("key", flat=True))
    return plain, custom


def _clean_profile(employee: Employee, changes: dict[str, Any]) -> dict[str, Any]:
    plain, custom = _allowed_fields()
    out: dict[str, Any] = {}
    custom_values = {}
    for key, value in changes.items():
        if key.startswith("custom:") and key[7:] in custom:
            custom_values[key[7:]] = value
        elif key in plain:
            value = str(value or "").strip()
            if key == "email" and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
                raise InvalidInput("Enter a valid email address", code="invalid_email")
            if key == "phone" and not re.fullmatch(r"\+?[0-9 ]{7,20}", value):
                raise InvalidInput("Enter a valid phone number", code="invalid_phone")
            out[key] = value
        else:
            raise NotAllowed(f"You cannot change '{key}' yourself; ask HR",
                             code="field_not_editable")
    if custom_values:
        cleaned = clean_custom_fields(custom_values, existing=employee.custom_fields,
                                      partial=True)
        for k in custom_values:
            out[f"custom:{k}"] = cleaned.get(k)
    if not out:
        raise InvalidInput("Nothing to change", code="no_changes")
    return out


def _current(employee: Employee, keys: list[str]) -> dict[str, Any]:
    return {k: (employee.custom_fields.get(k[7:]) if k.startswith("custom:")
                else getattr(employee, k)) for k in keys}


@transaction.atomic
def request_profile_change(employee: Employee, changes: dict[str, Any], *, by: Any,
                           reason: str = "") -> ChangeRequest:
    from apps.approvals import services as approvals

    features.require("portal")
    cleaned = _clean_profile(employee, changes)
    cr = ChangeRequest.objects.create(employee=employee, kind="profile", changes=cleaned,
                                      previous=_current(employee, list(cleaned)),
                                      reason=reason, requested_by=by)
    log_action("portal.profile_change_requested", actor=by, target=employee,
               changes={"fields": sorted(cleaned)})
    if not config.resolve("portal.profile_changes_need_approval"):
        apply_decision(cr, "approved")
        return cr
    approval = approvals.submit(cr, PROFILE_TYPE, by=by, employee=employee,
                                title=f"{employee.full_name}: change "
                                f"{', '.join(sorted(cleaned))}")
    cr.approval_request = approval
    cr.save(update_fields=["approval_request", "updated_at"])
    if approval.status != approval.Status.PENDING:
        apply_decision(cr, approval.status)
    return cr


@transaction.atomic
def request_bank_change(employee: Employee, details: dict[str, str], *, by: Any,
                        reason: str = "") -> ChangeRequest:
    """A new salary account. Always reviewed by a person: the company must have an approval
    chain for bank changes, and the employee is told by email when it takes effect."""
    from apps.approvals import services as approvals

    features.require("portal")
    number = re.sub(r"\D", "", details.get("account_number", ""))
    code = str(details.get("bank_code", "")).strip()
    if len(number) != 10:
        raise InvalidInput("Nigerian account numbers (NUBAN) have 10 digits",
                           code="invalid_account")
    if not re.fullmatch(r"[0-9A-Za-z]{3,10}", code):
        raise InvalidInput("Choose the bank", code="invalid_bank")
    if approvals.active_chain(BANK_TYPE) is None:
        raise NotAllowed("Bank account changes need an approval chain; ask HR to set one up "
                         f"for '{BANK_TYPE}'", code="no_approval_chain")
    if ChangeRequest.objects.filter(employee=employee, kind="bank", status="pending").exists():
        raise NotAllowed("You already have a bank change waiting for approval",
                         code="already_pending")
    clean = {"bank_code": code, "bank_name": str(details.get("bank_name", ""))[:100],
             "account_number": number,
             "account_name": str(details.get("account_name", ""))[:150]}
    cr = ChangeRequest.objects.create(employee=employee, kind="bank",
                                      changes={"bank_name": clean["bank_name"],
                                               "account": f"******{number[-4:]}"},
                                      bank_details=json.dumps(clean), reason=reason,
                                      requested_by=by)
    approval = approvals.submit(cr, BANK_TYPE, by=by, employee=employee,
                                title=f"{employee.full_name}: new salary account "
                                f"{clean['bank_name']} ******{number[-4:]}")
    cr.approval_request = approval
    cr.save(update_fields=["approval_request", "updated_at"])
    log_action("portal.bank_change_requested", actor=by, target=employee,
               changes={"account": f"******{number[-4:]}", "bank": clean["bank_name"]})
    return cr


def apply_decision(cr: ChangeRequest, status: str, *, note: str = "", by: Any = None) -> None:
    cr = ChangeRequest.objects.select_for_update().get(pk=cr.pk)
    if cr.status != ChangeRequest.Status.PENDING:
        return
    emp = cr.employee
    if status == "approved":
        if cr.kind == "profile":
            fields = []
            for key, value in cr.changes.items():
                if key.startswith("custom:"):
                    emp.custom_fields[key[7:]] = value
                    fields.append("custom_fields")
                else:
                    setattr(emp, key, value)
                    fields.append(key)
            emp.save(update_fields=[*set(fields), "updated_at"])
        else:
            d = json.loads(cr.bank_details)
            BankAccount.objects.filter(employee=emp).update(is_primary=False)
            acct = BankAccount.objects.create(employee=emp, bank_code=d["bank_code"],
                                              bank_name=d["bank_name"],
                                              account_number=d["account_number"],
                                              account_name=d["account_name"], is_primary=True)
            _notify(emp, "bank_details_changed", {"masked_account": acct.masked_number})
        log_action("portal.change_applied", actor=by, target=emp,
                   changes={"kind": cr.kind, "fields": sorted(cr.changes)})
    cr.status = {"approved": "approved", "rejected": "rejected"}.get(status, "cancelled")
    cr.decided_at, cr.decision_note = timezone.now(), note[:255]
    cr.bank_details = ""  # applied or not, the submitted details are not kept twice
    cr.save(update_fields=["status", "decided_at", "decision_note", "bank_details",
                           "updated_at"])
    if cr.status in ("approved", "rejected") and (cr.kind == "bank" or cr.approval_request_id):
        _notify(emp, "change_decision", {"what": cr.get_kind_display().lower(),
                                         "status": cr.status})


def on_approval_decided(sender: Any, request: Any, status: str, **kwargs: Any) -> None:
    if request.request_type not in (PROFILE_TYPE, BANK_TYPE):
        return
    with context.tenant_context(request.company_id), transaction.atomic():
        cr = ChangeRequest.objects.filter(pk=request.object_id).first()
        if cr is None:
            return
        last = request.actions.order_by("-created_at", "-id").first()
        apply_decision(cr, status, note=last.note if last else "",
                       by=last.actor if last else None)


@transaction.atomic
def cancel_change(cr: ChangeRequest, *, by: Any) -> ChangeRequest:
    if cr.status != ChangeRequest.Status.PENDING:
        raise NotAllowed(f"This request is already {cr.status}", code="invalid_transition")
    if cr.approval_request and cr.approval_request.status == "pending":
        a = cr.approval_request
        a.status, a.current_step, a.decided_at = a.Status.CANCELLED, None, timezone.now()
        a.save(update_fields=["status", "current_step", "decided_at", "updated_at"])
        a.actions.create(step_order=None, action="cancel", actor=by, note="")
    cr.status, cr.decided_at, cr.bank_details = "cancelled", timezone.now(), ""
    cr.save(update_fields=["status", "decided_at", "bank_details", "updated_at"])
    return cr


def _notify(employee: Employee, event: str, values: dict[str, Any]) -> None:
    from apps.notifications.services import Recipient, notify
    from apps.tenants.models import Company

    company = Company.objects.get(pk=employee.company_id)
    notify(event, [Recipient.for_employee(employee)],
           {"first_name": employee.first_name, "company": company.name, **values})


# --------------------------------------------------------------------------- invitations


def invite_employees(*, by: Any, employee_ids: list[int] | None = None,
                     accept_url: str = "") -> dict[str, Any]:
    """Invite employees who have an email but no WorkNexa account yet, as Employees."""
    from apps.accounts.models import Invitation
    from apps.accounts.services import invite

    qs = Employee.objects.filter(user__isnull=True, status="active")
    if employee_ids is not None:
        qs = qs.filter(pk__in=employee_ids)
    pending = {e.lower() for e in Invitation.objects.filter(
        accepted_at__isnull=True, revoked_at__isnull=True,
        expires_at__gt=timezone.now()).values_list("email", flat=True)}
    invited, skipped = [], []
    for emp in qs:
        if not emp.email:
            skipped.append({"employee": emp.employee_number, "reason": "No email address"})
        elif emp.email.lower() in pending:
            skipped.append({"employee": emp.employee_number, "reason": "Already invited"})
        else:
            try:
                invite(emp.email, role_names=["Employee"], by=by, accept_url=accept_url)
            except NotAllowed as exc:
                skipped.append({"employee": emp.employee_number, "reason": exc.args[0]})
                continue
            invited.append(emp.employee_number)
    return {"invited": invited, "skipped": skipped}
