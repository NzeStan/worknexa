from celery import shared_task

from apps.tenants.context import tenant_context


@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def deliver(self, notification_id: int, company_id: int) -> None:  # type: ignore[no-untyped-def]
    from .models import Notification
    from .services import deliver_now

    with tenant_context(company_id):
        n = Notification.objects.filter(pk=notification_id).first()
        if n is not None:
            deliver_now(n)
