from typing import Any

from django.apps import AppConfig
from django.db.models.signals import post_save


def _employee_saved(sender: Any, instance: Any, **kwargs: Any) -> None:
    from .services import sync_identity

    sync_identity(instance)


class AttendanceConfig(AppConfig):
    name = "apps.attendance"
    label = "attendance"
    verbose_name = "Attendance integration"

    def ready(self) -> None:
        from apps.approvals.services import approval_decided
        from apps.employees.models import Employee

        from .integration import on_approval_decided

        post_save.connect(_employee_saved, sender=Employee,
                          dispatch_uid="worknexa_sync_attendance_identity")
        approval_decided.connect(on_approval_decided,
                                 dispatch_uid="worknexa_attendance_approval_decided")
