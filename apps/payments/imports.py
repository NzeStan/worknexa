"""Template: payment results from the bank (bank-file batches)."""

from __future__ import annotations

from typing import Any

from apps.imports.spec import Column, ImportContext, ImportSpec, register

from . import services
from .models import PaymentBatch, PaymentItem


@register
class PaymentResultSpec(ImportSpec):
    key = "payment_results"
    title = "Payment results"
    description = ("What the bank did with each payment in a bank file, by reference. Rows "
                   "for payments already recorded the same way are left alone.")
    feature = "payments.bank_file"
    unique_columns = ("reference",)

    def columns(self, ctx: ImportContext | None = None) -> list[Column]:
        return [
            Column("reference", "Reference", required=True, max_length=60,
                   example="WNX2601ABCD0001-00001"),
            Column("status", "Status", kind="choice", required=True,
                   choices=("paid", "failed", "reversed"), example="paid"),
            Column("reason", "Reason", max_length=255, example="",
                   help="Why it failed, e.g. invalid account"),
            Column("bank_reference", "Bank reference", max_length=100, example=""),
        ]

    def validate(self, row: dict[str, Any], ctx: ImportContext) -> dict[str, str]:
        item = PaymentItem.objects.filter(reference=row["reference"]).select_related(
            "batch").first()
        if item is None:
            return {"reference": f"No payment with reference {row['reference']!r}"}
        if item.batch.method != PaymentBatch.Method.BANK_FILE:
            return {"reference": "This payment went through a provider"}
        if item.batch.status not in (PaymentBatch.Status.SENT, PaymentBatch.Status.PARTLY_FAILED,
                                     PaymentBatch.Status.COMPLETED, PaymentBatch.Status.FAILED):
            return {"reference": "This batch's file has not been downloaded"}
        if item.status == PaymentItem.Status.PAID and row["status"] == "failed":
            return {"status": "Already paid; use reversed if the bank returned it"}
        if item.status == PaymentItem.Status.CANCELLED:
            return {"reference": "This payment was cancelled"}
        return {}

    def commit_rows(self, rows: list[dict[str, Any]], ctx: ImportContext) -> dict[str, int]:
        changed, batches = 0, set()
        for row in rows:
            item = PaymentItem.objects.select_related("batch").get(reference=row["reference"])
            changed += services.record_result(
                item, row["status"], by=ctx.user, reason=row.get("reason") or "",
                provider_reference=row.get("bank_reference") or "")
            batches.add(item.batch_id)
        for batch in PaymentBatch.objects.filter(pk__in=batches):
            services.refresh_batch_status(batch, by=ctx.user)
        return {"created": 0, "updated": changed}
