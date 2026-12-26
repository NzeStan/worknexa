from django.urls import path
from rest_framework.routers import SimpleRouter

from .api import EventListView, InboxViewSet, PreferenceView, TemplateViewSet

router = SimpleRouter()
router.register("notification-templates", TemplateViewSet, basename="notification-template")
router.register("inbox", InboxViewSet, basename="inbox")

urlpatterns = [
    path("notification-events/", EventListView.as_view(), name="notification-events"),
    path("notification-preferences/", PreferenceView.as_view(), name="notification-preferences"),
    *router.urls,
]
