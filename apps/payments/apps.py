from django.apps import AppConfig


class PaymentsConfig(AppConfig):
    name = "apps.payments"
    label = "payments"

    def ready(self) -> None:
        from apps.approvals.services import approval_decided

        from . import imports  # noqa: F401  registers import templates
        from .services import on_approval_decided

        approval_decided.connect(on_approval_decided, dispatch_uid="worknexa_payments_decided")
