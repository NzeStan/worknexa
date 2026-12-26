from rest_framework.routers import SimpleRouter

from .api import AuditViewSet

router = SimpleRouter()
router.register("audit-log", AuditViewSet, basename="audit-log")

urlpatterns = router.urls
