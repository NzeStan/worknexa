from django.urls import path
from rest_framework.routers import SimpleRouter

from .api import ImportBatchViewSet, TemplateDownloadView, TemplateListView

router = SimpleRouter()
router.register("imports", ImportBatchViewSet, basename="import")

urlpatterns = [
    path("import-templates/", TemplateListView.as_view(), name="import-templates"),
    path("import-templates/<str:key>/download/", TemplateDownloadView.as_view(),
         name="import-template-download"),
    *router.urls,
]
