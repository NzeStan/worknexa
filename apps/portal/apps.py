from django.apps import AppConfig


class PortalConfig(AppConfig):
    name = "apps.portal"
    label = "portal"

    def ready(self) -> None:
        from apps.approvals.services import approval_decided

        from .services import on_approval_decided

        approval_decided.connect(on_approval_decided, dispatch_uid="worknexa_portal_decided")
