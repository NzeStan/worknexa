"""Background status checks for provider payouts (Celery beat, every 15 minutes)."""

from __future__ import annotations

from celery import shared_task

from apps.tenants import context


@shared_task
def refresh_open_batches() -> int:
    from apps.tenants.models import Company

    from . import services
    from .models import PaymentBatch

    count = 0
    with context.platform_context():
        open_ = list(PaymentBatch.all_objects.filter(
            method="monnify", status__in=("sent", "awaiting_otp")).values_list(
            "company_id", "pk"))
    for company_id, pk in open_:
        with context.tenant_context(Company.objects.get(pk=company_id)):
            services.refresh_from_monnify(PaymentBatch.objects.get(pk=pk))
            count += 1
    return count
