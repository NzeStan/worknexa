from django.urls import path
from rest_framework.routers import SimpleRouter

from .api import AcceptInvitationView, InvitationViewSet, MeView, RegisterView

router = SimpleRouter()
router.register("invitations", InvitationViewSet, basename="invitation")

urlpatterns = [
    path("auth/register/", RegisterView.as_view(), name="register"),
    path("auth/me/", MeView.as_view(), name="me"),
    path("invitations/accept/", AcceptInvitationView.as_view(), name="invitation-accept"),
    *router.urls,
]
