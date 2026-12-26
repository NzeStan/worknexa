from django.urls import path

from .api import FormulaTestView

urlpatterns = [
    path("formulas/test/", FormulaTestView.as_view(), name="formula-test"),
]
