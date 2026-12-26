from django.urls import path
from rest_framework.routers import SimpleRouter

from .api import (
    BalanceView,
    EntitlementViewSet,
    LeaveRequestViewSet,
    LeaveTypeViewSet,
    LedgerViewSet,
)

router = SimpleRouter()
router.register("leave-types", LeaveTypeViewSet, basename="leave-type")
router.register("leave-entitlements", EntitlementViewSet, basename="leave-entitlement")
router.register("leave-requests", LeaveRequestViewSet, basename="leave-request")
router.register("leave-ledger", LedgerViewSet, basename="leave-ledger")

urlpatterns = [
    path("leave-balances/", BalanceView.as_view(), name="leave-balances"),
    *router.urls,
]
