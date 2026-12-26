from django.urls import path

from .api import FeatureDetailView, FeatureListView, PlanListView

urlpatterns = [
    path("plans/", PlanListView.as_view(), name="plans"),
    path("features/", FeatureListView.as_view(), name="features"),
    path("features/<str:key>/", FeatureDetailView.as_view(), name="feature-detail"),
]
