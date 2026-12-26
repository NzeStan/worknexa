from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import CompanyActivateView, CompanyView, MemberViewSet

router = SimpleRouter()
router.register("members", MemberViewSet, basename="member")

urlpatterns = [
    path("company/", CompanyView.as_view(), name="company"),
    path("company/activate/", CompanyActivateView.as_view(), name="company-activate"),
    *router.urls,
]
