"""The package's API viewsets, each wrapped in WorkNexa's company scoping.

``VIEWSET_OVERRIDES`` points every package route here. Each class is the package's own viewset
with ``CompanyScopedMixin`` in front, so a request runs inside exactly one company (from the
user's membership and ``X-Company-ID``), and the owner resolver, permissions and employee
lookups all see that company.
"""

from __future__ import annotations

from fingerprint_attendance.api import views as fpa_views

from apps.tenants.api import CompanyScopedMixin

#: the package's routes and viewsets (fingerprint_attendance.api.urls.DEFAULT_VIEWSETS)
PACKAGE_VIEWSETS: dict[str, str] = {
    "device-groups": "DeviceGroupViewSet",
    "devices": "DeviceViewSet",
    "enrollees": "EnrolleeViewSet",
    "consents": "ConsentRecordViewSet",
    "templates": "FingerprintTemplateViewSet",
    "enrollment-sessions": "EnrollmentSessionViewSet",
    "enrollment-agents": "EnrollmentAgentViewSet",
    "commands": "DeviceCommandViewSet",
    "punches": "PunchViewSet",
    "attendance-days": "AttendanceDayViewSet",
    "attendance-adjustments": "AttendanceAdjustmentViewSet",
    "attendance-policies": "AttendancePolicyViewSet",
    "attendance-periods": "AttendancePeriodViewSet",
    "attendance-imports": "AttendanceImportViewSet",
    "holidays": "HolidayViewSet",
    "work-schedules": "WorkScheduleViewSet",
    "shift-assignments": "ShiftAssignmentViewSet",
    "webhooks": "WebhookEndpointViewSet",
    "webhook-deliveries": "WebhookDeliveryViewSet",
    "device-events": "DeviceEventLogViewSet",
    "audit-log": "AuditLogViewSet",
}


def _wrap(base: type) -> type:
    return type(base.__name__, (CompanyScopedMixin, base), {
        "__module__": __name__,
        "__doc__": base.__doc__,
    })


for _name in PACKAGE_VIEWSETS.values():
    globals()[_name] = _wrap(getattr(fpa_views, _name))


class AttendanceSummaryView(CompanyScopedMixin, fpa_views.AttendanceSummaryView):
    worknexa_area = "attendance_summary"


class CalendarView(CompanyScopedMixin, fpa_views.CalendarView):
    worknexa_area = "calendar"


#: value for FINGERPRINT_ATTENDANCE["VIEWSET_OVERRIDES"]
VIEWSET_OVERRIDES = {prefix: f"{__name__}.{name}" for prefix, name in PACKAGE_VIEWSETS.items()}
