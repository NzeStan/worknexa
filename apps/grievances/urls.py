from django.urls import path
from rest_framework.routers import SimpleRouter

from .api import AnonymousView, CaseViewSet, CategoryViewSet, MyGrievancesViewSet

router = SimpleRouter()
router.register("grievance-categories", CategoryViewSet, basename="grievance-category")
router.register("grievance-cases", CaseViewSet, basename="grievance-case")
router.register("grievances", MyGrievancesViewSet, basename="grievance")

urlpatterns = [
    path("grievances/anonymous/", AnonymousView.as_view(), name="grievance-anonymous"),
    *router.urls,
]
