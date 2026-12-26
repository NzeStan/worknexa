from django.urls import path
from rest_framework.routers import SimpleRouter

from .api import PermissionCatalogueView, RoleAssignmentViewSet, RoleViewSet

router = SimpleRouter()
router.register("roles", RoleViewSet, basename="role")
router.register("role-assignments", RoleAssignmentViewSet, basename="role-assignment")

urlpatterns = [
    path("permissions/", PermissionCatalogueView.as_view(), name="permissions"),
    *router.urls,
]
