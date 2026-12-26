from rest_framework.routers import SimpleRouter

from .api import CustomFieldViewSet, EmployeeViewSet

router = SimpleRouter()
router.register("employees", EmployeeViewSet, basename="employee")
router.register("custom-fields", CustomFieldViewSet, basename="custom-field")

urlpatterns = router.urls
