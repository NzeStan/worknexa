from django.urls import path
from rest_framework.routers import SimpleRouter

from .api import (
    CompanyChangesViewSet,
    InviteEmployeesView,
    MyAttendanceView,
    MyChangesViewSet,
    OverviewView,
)

router = SimpleRouter()
router.register("portal/me/change-requests", MyChangesViewSet, basename="my-change-request")
router.register("change-requests", CompanyChangesViewSet, basename="change-request")

urlpatterns = [
    path("portal/me/", OverviewView.as_view(), name="portal-me"),
    path("portal/me/attendance/", MyAttendanceView.as_view(), name="portal-attendance"),
    path("portal/invite-employees/", InviteEmployeesView.as_view(), name="portal-invite"),
    *router.urls,
]
