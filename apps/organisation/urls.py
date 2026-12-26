from rest_framework.routers import SimpleRouter

from .api import (
    CategoryViewSet,
    DepartmentViewSet,
    DesignationViewSet,
    GradeViewSet,
    LocationViewSet,
)

router = SimpleRouter()
router.register("departments", DepartmentViewSet, basename="department")
router.register("locations", LocationViewSet, basename="location")
router.register("designations", DesignationViewSet, basename="designation")
router.register("grades", GradeViewSet, basename="grade")
router.register("employment-categories", CategoryViewSet, basename="employment-category")

urlpatterns = router.urls
