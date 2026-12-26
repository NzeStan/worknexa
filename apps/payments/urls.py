from django.urls import path
from rest_framework.routers import SimpleRouter

from .api import BatchViewSet, ConnectionView, FormatViewSet, RunPaymentsView, VerifyAccountsView

router = SimpleRouter()
router.register("bank-file-formats", FormatViewSet, basename="bank-file-format")
router.register("payment-batches", BatchViewSet, basename="payment-batch")

urlpatterns = [
    path("payments/monnify/", ConnectionView.as_view(), name="monnify-connection"),
    path("payments/verify-accounts/", VerifyAccountsView.as_view(), name="verify-accounts"),
    path("payments/summary/", RunPaymentsView.as_view(), name="payments-summary"),
    *router.urls,
]
