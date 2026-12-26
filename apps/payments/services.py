"""Payment batches: prepare, hand over (bank file or provider), reconcile, close the payroll."""

from __future__ import annotations

import csv
import io
import re
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from apps.audit.services import log_action
from apps.configuration import services as config
from apps.core.exceptions import InvalidInput, NotAllowed
from apps.employees.models import BankAccount
from apps.features import services as features
from apps.payroll.models import PayrollLine, PayrollRun
from apps.tenants import context

from . import monnify
from .models import FILE_FIELDS, BankFileFormat, PaymentBatch, PaymentItem, ProviderAccount

REQUEST_TYPE = "payment"
ZERO = Decimal("0")

#: built-in layout; companies add their bank's own layout as a BankFileFormat
STANDARD_COLUMNS = [
    {"header": "Beneficiary Name", "field": "account_name"},
    {"header": "Account Number", "field": "account_number"},
    {"header": "Bank Code", "field": "bank_code"},
    {"header": "Bank Name", "field": "bank_name"},
    {"header": "Amount", "field": "amount"},
    {"header": "Narration", "field": "narration"},
    {"header": "Reference", "field": "reference"},
]


def _company():
    from apps.tenants.models import Company

    return Company.objects.get(pk=context.require_company_id())


def narration_for(run: PayrollRun) -> str:
    template = str(config.resolve("payments.narration"))
    text = template.replace("{period}", f"{run.period_start:%b %Y}").replace(
        "{company}", _company().name)
    return re.sub(r"[^A-Za-z0-9 .,/&()-]", "", text)[:100]


def provider_account() -> ProviderAccount:
    acct = ProviderAccount.objects.filter(provider="monnify", is_active=True).first()
    if acct is None:
        raise NotAllowed("Connect the company's Monnify account first", code="not_connected")
    return acct


# --------------------------------------------------------------------------- preparing


def unpaid_lines(run: PayrollRun) -> list[PayrollLine]:
    covered = PaymentItem.objects.filter(line__run=run, status__in=PaymentItem.ACTIVE) \
        .values_list("line_id", flat=True)
    return list(run.lines.filter(status=PayrollLine.Status.OK, net__gt=0)
                .exclude(pk__in=covered).select_related("employee"))


@transaction.atomic
def prepare_batch(run: PayrollRun, method: str, *, by: Any,
                  file_format: BankFileFormat | None = None) -> PaymentBatch:
    """Snapshot the unpaid lines of an approved payroll with each person's primary account.
    People with no bank account are left out and listed as warnings."""
    run = PayrollRun.objects.select_for_update().get(pk=run.pk)
    if method == PaymentBatch.Method.BANK_FILE:
        features.require("payments.bank_file")
    elif method == PaymentBatch.Method.MONNIFY:
        features.require("payments.monnify")
        provider_account()
    else:
        raise InvalidInput(f"Unknown payment method {method!r}", code="unknown_method")
    if run.status != PayrollRun.Status.APPROVED:
        raise NotAllowed("Only an approved payroll can be paid", code="not_approved")
    if PaymentBatch.objects.filter(run=run, status__in=PaymentBatch.OPEN).exists():
        raise NotAllowed("Finish or cancel the open payment batch for this payroll first",
                         code="open_batch")
    lines = unpaid_lines(run)
    if not lines:
        raise NotAllowed("Everyone in this payroll is paid or being paid", code="nothing_to_pay")
    accounts = {}
    for b in BankAccount.objects.filter(employee_id__in=[ln.employee_id for ln in lines]) \
            .order_by("employee_id", "-is_primary", "-created_at"):
        accounts.setdefault(b.employee_id, b)
    seq = PaymentBatch.all_objects.filter(company_id=run.company_id).count() + 1
    batch = PaymentBatch.objects.create(
        run=run, method=method, narration=narration_for(run), created_by=by,
        file_format=file_format,
        reference=f"WNX{run.period_start:%y%m}{run.uuid.hex[:4].upper()}{seq:04d}")
    warnings, total, count = [], ZERO, 0
    for ln in lines:
        acct = accounts.get(ln.employee_id)
        if acct is None:
            warnings.append({"employee": ln.employee.employee_number,
                             "message": "No bank account; not included"})
            continue
        PaymentItem.objects.create(
            batch=batch, line=ln, employee=ln.employee, amount=ln.net, bank_code=acct.bank_code,
            bank_name=acct.bank_name, account_number=acct.account_number,
            account_name=acct.account_name or ln.employee.full_name,
            reference=f"{batch.reference}-{count + 1:05d}")
        total += ln.net
        count += 1
    if not count:
        raise NotAllowed("Nobody in this payroll has a bank account", code="no_bank_accounts")
    batch.total, batch.count, batch.warnings = total, count, warnings
    batch.save(update_fields=["total", "count", "warnings", "updated_at"])
    log_action("payments.batch_prepared", actor=by, target=batch,
               changes={"method": method, "count": count, "total": total})
    return batch


# --------------------------------------------------------------------------- bank file


def _cell(item: PaymentItem, field: str, fmt: Any) -> Any:
    if field == "amount":
        return str(int(item.amount * 100)) if fmt["amount_format"] == "kobo" else \
            f"{item.amount:.2f}"
    return {
        "account_number": item.account_number, "account_name": item.account_name,
        "bank_code": item.bank_code, "bank_name": item.bank_name,
        "narration": item.batch.narration, "reference": item.reference,
        "employee_number": item.employee.employee_number,
        "employee_name": item.employee.full_name, "email": item.employee.email,
        "phone": item.employee.phone,
        "pay_date": item.batch.run.pay_date.strftime(fmt["date_format"]),
        "payslip_number": item.line.payslip_number,
    }[field]


def validate_columns(columns: Any) -> list[dict[str, str]]:
    if not isinstance(columns, list) or not columns:
        raise InvalidInput("Give at least one column", code="invalid_columns")
    for c in columns:
        if not isinstance(c, dict) or not isinstance(c.get("header"), str):
            raise InvalidInput('Each column needs a "header"', code="invalid_columns")
        if ("field" in c) == ("value" in c):
            raise InvalidInput('Each column needs a "field" or a fixed "value"',
                               code="invalid_columns")
        if "field" in c and c["field"] not in FILE_FIELDS:
            raise InvalidInput(f"Unknown field {c['field']!r}", code="invalid_columns",
                               details={"fields": sorted(FILE_FIELDS)})
    return columns


def bank_file(batch: PaymentBatch, *, by: Any) -> tuple[bytes, str, str]:
    """The batch as a bulk-payment file. Downloading hands the batch to the company's bank."""
    batch = PaymentBatch.objects.get(pk=batch.pk)
    if batch.method != PaymentBatch.Method.BANK_FILE:
        raise NotAllowed("This batch is paid through a provider", code="wrong_method")
    if batch.status not in (PaymentBatch.Status.PREPARED, PaymentBatch.Status.SENT):
        raise NotAllowed(f"A {batch.get_status_display().lower()} batch has no file",
                         code="invalid_transition")
    f = batch.file_format
    fmt = {"columns": f.columns if f else STANDARD_COLUMNS,
           "file_type": f.file_type if f else "csv",
           "include_header": f.include_header if f else True,
           "amount_format": f.amount_format if f else "naira",
           "date_format": f.date_format if f else "%d/%m/%Y"}
    items = list(batch.items.exclude(status=PaymentItem.Status.CANCELLED)
                 .select_related("employee", "line", "batch__run"))
    rows = [[c["header"] for c in fmt["columns"]]] if fmt["include_header"] else []
    for it in items:
        rows.append([c["value"] if "value" in c else _cell(it, c["field"], fmt)
                     for c in fmt["columns"]])
    name = f"{batch.reference}.{fmt['file_type']}"
    if fmt["file_type"] == "xlsx":
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.title = "Payments"
        for r in rows:
            ws.append(r)
        for col in ws.columns:  # account numbers and codes must stay text (leading zeros)
            for cell in col:
                cell.number_format = "@"
        buf = io.BytesIO()
        wb.save(buf)
        content, mime = buf.getvalue(), \
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        out = io.StringIO()
        csv.writer(out).writerows(rows)
        content, mime = out.getvalue().encode(), "text/csv"
    with transaction.atomic():
        b = PaymentBatch.objects.select_for_update().get(pk=batch.pk)
        b.downloads += 1
        if b.status == PaymentBatch.Status.PREPARED:
            b.status, b.sent_at = PaymentBatch.Status.SENT, timezone.now()
            b.items.filter(status=PaymentItem.Status.PENDING).update(status="sent")
        b.save(update_fields=["downloads", "status", "sent_at", "updated_at"])
    log_action("payments.bank_file_downloaded", actor=by, target=batch,
               changes={"download": b.downloads, "count": len(items)})
    return content, name, mime


# --------------------------------------------------------------------------- results


@transaction.atomic
def record_result(item: PaymentItem, status: str, *, by: Any = None, reason: str = "",
                  provider_reference: str = "", provider_status: str = "") -> bool:
    """Set one payment's outcome; returns True if it changed. Paid stays paid unless reversed."""
    item = PaymentItem.objects.select_for_update().get(pk=item.pk)
    if status not in ("paid", "failed", "reversed"):
        raise InvalidInput("Status must be paid, failed or reversed", code="invalid_status")
    if item.status == status or item.status == PaymentItem.Status.CANCELLED:
        return False
    if item.status == PaymentItem.Status.PAID and status == "failed":
        raise NotAllowed(f"{item.reference} is already paid; use reversed if the bank "
                         "returned it", code="already_paid")
    if item.batch.status in (PaymentBatch.Status.PREPARED, PaymentBatch.Status.AWAITING_APPROVAL,
                             PaymentBatch.Status.READY, PaymentBatch.Status.CANCELLED):
        raise NotAllowed("This batch has not been sent", code="not_sent")
    item.status = status
    item.failure_reason = reason[:255] if status != "paid" else ""
    item.provider_reference = provider_reference or item.provider_reference
    item.provider_status = provider_status or item.provider_status
    item.paid_at = timezone.now() if status == "paid" else None
    item.save()
    log_action(f"payments.item_{status}", actor=by, target=item.batch,
               changes={"reference": item.reference, "reason": reason})
    return True


def refresh_batch_status(batch: PaymentBatch, *, by: Any = None) -> PaymentBatch:
    """Work out the batch from its items, and close the payroll once everyone is paid."""
    batch = PaymentBatch.objects.get(pk=batch.pk)
    if batch.status not in (PaymentBatch.Status.SENT, PaymentBatch.Status.AWAITING_OTP,
                            PaymentBatch.Status.PARTLY_FAILED, PaymentBatch.Status.COMPLETED):
        return batch
    counts = dict(batch.items.values_list("status").annotate(n=Count("id")))
    open_ = counts.get("pending", 0) + counts.get("sent", 0)
    failed = counts.get("failed", 0) + counts.get("reversed", 0)
    if open_:
        new = batch.status
    elif failed and not counts.get("paid"):
        new = PaymentBatch.Status.FAILED
    elif failed:
        new = PaymentBatch.Status.PARTLY_FAILED
    else:
        new = PaymentBatch.Status.COMPLETED
    if new != batch.status:
        batch.status = new
        batch.completed_at = timezone.now() if not open_ else None
        batch.save(update_fields=["status", "completed_at", "updated_at"])
        log_action("payments.batch_status", actor=by, target=batch, changes={"status": new})
    _close_run_if_paid(batch.run, by=by)
    return batch


def _close_run_if_paid(run: PayrollRun, *, by: Any) -> None:
    from apps.payroll import services as payroll

    run.refresh_from_db()
    if run.status != PayrollRun.Status.APPROVED:
        return
    payable = run.lines.filter(status=PayrollLine.Status.OK, net__gt=0)
    paid = payable.filter(payment_items__status=PaymentItem.Status.PAID).distinct().count()
    if paid == payable.count():
        refs = ", ".join(PaymentBatch.objects.filter(run=run, status__in=(
            "completed", "partly_failed")).values_list("reference", flat=True))
        payroll.mark_paid(run, by=by, reference=refs or "payment batches")


@transaction.atomic
def mark_all_paid(batch: PaymentBatch, *, by: Any, note: str) -> PaymentBatch:
    """The bank confirmed the whole file. Items already marked failed stay failed."""
    batch = PaymentBatch.objects.select_for_update().get(pk=batch.pk)
    if batch.method != PaymentBatch.Method.BANK_FILE:
        raise NotAllowed("Provider batches are updated by the provider", code="wrong_method")
    if batch.status != PaymentBatch.Status.SENT:
        raise NotAllowed("Download the file and upload it to the bank first", code="not_sent")
    if not note.strip():
        raise InvalidInput("Give the bank's confirmation or reference", code="reason_required")
    for it in batch.items.filter(status__in=("pending", "sent")):
        record_result(it, "paid", by=by, provider_reference=note)
    return refresh_batch_status(batch, by=by)


@transaction.atomic
def cancel_batch(batch: PaymentBatch, *, by: Any, note: str = "") -> PaymentBatch:
    batch = PaymentBatch.objects.select_for_update().get(pk=batch.pk)
    allowed = (PaymentBatch.Status.PREPARED, PaymentBatch.Status.AWAITING_APPROVAL,
               PaymentBatch.Status.READY)
    if batch.method == PaymentBatch.Method.BANK_FILE and batch.status == "sent" and \
            not batch.items.filter(status__in=("paid", "reversed")).exists():
        allowed = (*allowed, PaymentBatch.Status.SENT)  # e.g. the bank rejected the file
    if batch.status not in allowed:
        raise NotAllowed("Money may already have moved; this batch cannot be cancelled",
                         code="invalid_transition")
    if batch.approval_request and batch.approval_request.status == "pending":
        a = batch.approval_request
        a.status, a.current_step, a.decided_at = a.Status.CANCELLED, None, timezone.now()
        a.save(update_fields=["status", "current_step", "decided_at", "updated_at"])
    batch.items.exclude(status="paid").update(status=PaymentItem.Status.CANCELLED)
    batch.status = PaymentBatch.Status.CANCELLED
    batch.provider_message = note[:255]
    batch.save(update_fields=["status", "provider_message", "updated_at"])
    log_action("payments.batch_cancelled", actor=by, target=batch, changes={"note": note})
    return batch


# --------------------------------------------------------------------------- Monnify


@transaction.atomic
def request_release(batch: PaymentBatch, *, by: Any) -> PaymentBatch:
    """Provider payouts move money, so they go through the company's ``payment`` approval
    chain (amount = batch total) before anything is sent."""
    from apps.approvals import services as approvals

    batch = PaymentBatch.objects.select_for_update().get(pk=batch.pk)
    if batch.method != PaymentBatch.Method.MONNIFY:
        raise NotAllowed("Bank files need no release; download the file", code="wrong_method")
    if batch.status != PaymentBatch.Status.PREPARED:
        raise NotAllowed("This batch has already been released", code="invalid_transition")
    batch.status = PaymentBatch.Status.AWAITING_APPROVAL
    batch.save(update_fields=["status", "updated_at"])
    approval = approvals.submit(batch, REQUEST_TYPE, by=by, amount=batch.total,
                                title=f"Pay {batch.count} people ₦{batch.total:,.2f} "
                                f"({batch.run.name}) from Monnify")
    batch.approval_request = approval
    batch.save(update_fields=["approval_request", "updated_at"])
    log_action("payments.release_requested", actor=by, target=batch)
    if approval.status != approval.Status.PENDING:
        transaction.on_commit(lambda: _after_decision(batch.pk, approval.status))
    return batch


def on_approval_decided(sender: Any, request: Any, status: str, **kwargs: Any) -> None:
    if request.request_type != REQUEST_TYPE:
        return
    with context.tenant_context(request.company_id):
        _after_decision(int(request.object_id), status)


def _after_decision(batch_id: int, status: str) -> None:
    batch = PaymentBatch.objects.filter(pk=batch_id).first()
    if batch is None or batch.status != PaymentBatch.Status.AWAITING_APPROVAL:
        return
    if status == "approved":
        batch.status = PaymentBatch.Status.READY
        batch.save(update_fields=["status", "updated_at"])
        send_to_monnify(batch, by=None)
    elif status in ("rejected", "cancelled"):
        batch.status = PaymentBatch.Status.PREPARED if status == "cancelled" else \
            PaymentBatch.Status.REJECTED
        if status == "rejected":
            batch.items.update(status=PaymentItem.Status.CANCELLED)
        batch.save(update_fields=["status", "updated_at"])


def send_to_monnify(batch: PaymentBatch, *, by: Any) -> PaymentBatch:
    """Send an approved batch. Safe to retry: Monnify refuses a repeated batch reference, and a
    batch is only sent from READY."""
    with transaction.atomic():
        batch = PaymentBatch.objects.select_for_update().get(pk=batch.pk)
        if batch.status != PaymentBatch.Status.READY:
            raise NotAllowed("Only an approved batch that has not been sent can be sent",
                             code="invalid_transition")
        if not features.is_enabled("payments.monnify"):
            raise NotAllowed("Monnify payouts are switched off", code="feature_disabled")
        acct = provider_account()
        items = [{"amount": it.amount, "reference": it.reference, "bank_code": it.bank_code,
                  "account_number": it.account_number}
                 for it in batch.items.filter(status=PaymentItem.Status.PENDING)]
        try:
            body = monnify.MonnifyClient(acct).bulk_transfer(
                reference=batch.reference, title=f"{_company().name} {batch.run.name}",
                narration=batch.narration, items=items) or {}
        except monnify.MonnifyError as exc:
            batch.provider_message = exc.message[:255]
            batch.save(update_fields=["provider_message", "updated_at"])
            log_action("payments.send_failed", actor=by, target=batch,
                       changes={"error": exc.message})
            if exc.code == "unreachable":  # outcome unknown: check status before any retry
                batch.status = PaymentBatch.Status.SENT
                batch.save(update_fields=["status", "updated_at"])
            return batch
        provider = str(body.get("batchStatus") or body.get("status") or "")
        batch.provider_status = provider
        batch.status = monnify.BATCH_STATUS.get(provider, PaymentBatch.Status.SENT)
        batch.sent_at = timezone.now()
        batch.provider_message = ""
        batch.save(update_fields=["status", "provider_status", "sent_at", "provider_message",
                                  "updated_at"])
        batch.items.filter(status=PaymentItem.Status.PENDING).update(status="sent")
    log_action("payments.sent", actor=by, target=batch, changes={"provider_status": provider})
    if batch.status == PaymentBatch.Status.FAILED:
        batch.items.filter(status="sent").update(status=PaymentItem.Status.FAILED,
                                                 failure_reason=provider)
        refresh_batch_status(batch, by=by)
    return batch


def authorize(batch: PaymentBatch, otp: str, *, by: Any) -> PaymentBatch:
    batch = PaymentBatch.objects.get(pk=batch.pk)
    if batch.status != PaymentBatch.Status.AWAITING_OTP:
        raise NotAllowed("This batch is not waiting for an OTP", code="invalid_transition")
    if not re.fullmatch(r"\d{4,10}", otp or ""):
        raise InvalidInput("Enter the OTP Monnify sent to the company's email", code="bad_otp")
    try:
        body = monnify.MonnifyClient(provider_account()).authorize(batch.reference, otp) or {}
    except monnify.MonnifyError as exc:
        raise NotAllowed(f"Monnify refused the OTP: {exc.message}", code="otp_refused") from None
    provider = str(body.get("batchStatus") or body.get("status") or "AWAITING_PROCESSING")
    batch.provider_status = provider
    batch.status = monnify.BATCH_STATUS.get(provider, PaymentBatch.Status.SENT)
    if batch.status == "awaiting_otp":
        batch.status = PaymentBatch.Status.SENT
    batch.save(update_fields=["status", "provider_status", "updated_at"])
    log_action("payments.authorized", actor=by, target=batch)  # never log the OTP
    return batch


def resend_otp(batch: PaymentBatch, *, by: Any) -> None:
    batch = PaymentBatch.objects.get(pk=batch.pk)
    if batch.status != PaymentBatch.Status.AWAITING_OTP:
        raise NotAllowed("This batch is not waiting for an OTP", code="invalid_transition")
    try:
        monnify.MonnifyClient(provider_account()).resend_otp(batch.reference)
    except monnify.MonnifyError as exc:
        raise NotAllowed(exc.message, code="provider_error") from None
    log_action("payments.otp_resent", actor=by, target=batch)


def refresh_from_monnify(batch: PaymentBatch, *, by: Any = None) -> PaymentBatch:
    """Ask Monnify for each payment's status (the source of truth; webhooks only speed it up)."""
    batch = PaymentBatch.objects.get(pk=batch.pk)
    if batch.method != PaymentBatch.Method.MONNIFY or batch.status not in (
            PaymentBatch.Status.SENT, PaymentBatch.Status.AWAITING_OTP):
        return batch
    try:
        rows = monnify.MonnifyClient(provider_account()).transactions(batch.reference)
    except monnify.MonnifyError as exc:
        batch.provider_message = exc.message[:255]
        batch.save(update_fields=["provider_message", "updated_at"])
        return batch
    by_ref = {it.reference: it for it in batch.items.all()}
    for row in rows:
        item = by_ref.get(row.get("reference", ""))
        status = monnify.ITEM_STATUS.get(str(row.get("status", "")).upper())
        if item is None or status is None:
            continue
        try:
            record_result(item, status, by=by, reason=row.get("transactionDescription", ""),
                          provider_reference=row.get("transactionReference", ""),
                          provider_status=str(row.get("status")))
        except NotAllowed:
            continue
    return refresh_batch_status(batch, by=by)


def handle_webhook(account: ProviderAccount, payload: dict[str, Any], *, signed: bool) -> str:
    """A Monnify disbursement event. Signed events are applied; unsigned ones (Monnify's
    sandbox sends none) only trigger a status check with Monnify."""
    event = payload.get("eventType", "")
    data = payload.get("eventData") or {}
    if event not in ("SUCCESSFUL_DISBURSEMENT", "FAILED_DISBURSEMENT", "REVERSED_DISBURSEMENT"):
        return "ignored"
    item = PaymentItem.objects.filter(reference=data.get("reference", "")).select_related(
        "batch").first()
    if item is None:
        return "unknown_reference"
    if not signed:
        refresh_from_monnify(item.batch)
        return "checked"
    status = {"SUCCESSFUL_DISBURSEMENT": "paid", "FAILED_DISBURSEMENT": "failed",
              "REVERSED_DISBURSEMENT": "reversed"}[event]
    try:
        record_result(item, status, reason=data.get("transactionDescription", ""),
                      provider_reference=data.get("transactionReference", ""),
                      provider_status=str(data.get("status", "")))
    except NotAllowed:
        return "ignored"
    refresh_batch_status(item.batch)
    return "applied"


def verify_accounts(*, by: Any, employee_ids: list[int] | None = None) -> list[dict[str, str]]:
    """Name enquiry through the company's Monnify account. A match records verified_at; a
    mismatch is reported (a common sign of a ghost worker or a typo)."""
    features.require("payments.monnify")
    client = monnify.MonnifyClient(provider_account())
    qs = BankAccount.objects.filter(is_primary=True).select_related("employee")
    if employee_ids is not None:
        qs = qs.filter(employee_id__in=employee_ids)
    report = []
    for acct in qs:
        emp = acct.employee
        try:
            name = client.account_name(acct.account_number, acct.bank_code)
        except monnify.MonnifyError as exc:
            report.append({"employee": emp.employee_number, "result": "error",
                           "detail": exc.message})
            continue
        words = {w for w in re.split(r"[^a-z0-9]+", name.lower()) if w}
        match = emp.first_name.lower() in words and emp.last_name.lower() in words
        acct.account_name = name[:150]
        acct.verified_at = timezone.now() if match else None
        acct.save(update_fields=["account_name", "verified_at", "updated_at"])
        report.append({"employee": emp.employee_number, "result": "match" if match else
                       "mismatch", "detail": name})
    log_action("payments.accounts_verified", actor=by,
               changes={"checked": len(report),
                        "mismatches": sum(r["result"] == "mismatch" for r in report)})
    return report


def summary(run: PayrollRun) -> dict[str, Any]:
    lines = run.lines.filter(status=PayrollLine.Status.OK, net__gt=0)
    paid = PaymentItem.objects.filter(line__run=run, status="paid")
    return {"people": lines.count(), "net": str(lines.aggregate(s=Sum("net"))["s"] or ZERO),
            "paid_people": paid.values("line").distinct().count(),
            "paid": str(paid.aggregate(s=Sum("amount"))["s"] or ZERO),
            "failed": PaymentItem.objects.filter(line__run=run).filter(
                Q(status="failed") | Q(status="reversed")).count(),
            "unpaid": len(unpaid_lines(run))}

