from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from apps.attendance.viewsets import AttendanceSummaryView, CalendarView
from apps.payments.api import MonnifyWebhookView

api_v1 = [
    path("auth/token/", TokenObtainPairView.as_view(), name="token-obtain"),
    path("auth/token/refresh/", TokenRefreshView.as_view(), name="token-refresh"),
    path("", include("apps.accounts.urls")),
    path("", include("apps.tenants.urls")),
    path("", include("apps.features.urls")),
    path("", include("apps.configuration.urls")),
    path("", include("apps.rules.urls")),
    path("", include("apps.permissions.urls")),
    path("", include("apps.approvals.urls")),
    path("", include("apps.imports.urls")),
    path("", include("apps.organisation.urls")),
    path("", include("apps.employees.urls")),
    path("", include("apps.notifications.urls")),
    path("", include("apps.audit.urls")),
    path("", include("apps.attendance.urls")),
    path("", include("apps.leave.urls")),
    path("", include("apps.payroll.urls")),
    path("", include("apps.payments.urls")),
    path("", include("apps.portal.urls")),
    path("", include("apps.grievances.urls")),
]

# Attendance engine API (django-fingerprint-attendance) under WorkNexa company scoping.
# The two plain views are wrapped here; every viewset is wrapped via VIEWSET_OVERRIDES.
attendance_api = [
    path("v1/attendance-summary/", AttendanceSummaryView.as_view(),
         name="worknexa-attendance-summary"),
    path("v1/calendar/", CalendarView.as_view(), name="worknexa-attendance-calendar"),
    path("", include("fingerprint_attendance.api.urls", namespace="fingerprint_attendance_api")),
]

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", include(api_v1)),
    path("api/attendance/", include(attendance_api)),
    path("api/payments/webhooks/monnify/<uuid:company>/", MonnifyWebhookView.as_view(),
         name="monnify-webhook"),
    # ZKTeco ADMS push endpoints (/iclock/...): devices identify themselves by serial number.
    path("", include("fingerprint_attendance.adms.urls")),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
]
