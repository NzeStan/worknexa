from django.urls import path
from rest_framework.routers import SimpleRouter

from .api import (
    CatalogueView,
    ComponentViewSet,
    EarnedToDateView,
    InputViewSet,
    PayRecordViewSet,
    PayslipViewSet,
    PreviewView,
    RuleViewSet,
    RunViewSet,
    VariableViewSet,
)

router = SimpleRouter()
router.register("pay-components", ComponentViewSet, basename="pay-component")
router.register("pay-component-rules", RuleViewSet, basename="pay-component-rule")
router.register("pay-variables", VariableViewSet, basename="pay-variable")
router.register("pay-records", PayRecordViewSet, basename="pay-record")
router.register("payroll-inputs", InputViewSet, basename="payroll-input")
router.register("payroll-runs", RunViewSet, basename="payroll-run")
router.register("payslips", PayslipViewSet, basename="payslip")

urlpatterns = [
    path("payroll/variables/", CatalogueView.as_view(), name="payroll-variables"),
    path("payroll/preview/", PreviewView.as_view(), name="payroll-preview"),
    path("payroll/earned-to-date/", EarnedToDateView.as_view(), name="earned-to-date"),
    *router.urls,
]
