from rest_framework.routers import SimpleRouter

from .api import DeviceClaimViewSet

router = SimpleRouter()
router.register("attendance/device-claims", DeviceClaimViewSet, basename="device-claim")

urlpatterns = router.urls
