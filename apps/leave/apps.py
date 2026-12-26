from django.apps import AppConfig


class LeaveConfig(AppConfig):
    name = "apps.leave"
    label = "leave"

    def ready(self) -> None:
        from apps.approvals.services import approval_decided
        from apps.attendance.integration import absence_sources

        from . import imports  # noqa: F401  registers import templates
        from .services import leave_absences, on_approval_decided

        approval_decided.connect(on_approval_decided, dispatch_uid="worknexa_leave_decided")
        if leave_absences not in absence_sources:
            absence_sources.append(leave_absences)  # approved leave fills attendance days
