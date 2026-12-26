from rest_framework.routers import SimpleRouter

from .api import ChainViewSet, RequestViewSet

router = SimpleRouter()
router.register("approval-chains", ChainViewSet, basename="approval-chain")
router.register("approval-requests", RequestViewSet, basename="approval-request")

urlpatterns = router.urls
