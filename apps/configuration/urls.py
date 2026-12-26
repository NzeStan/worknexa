from django.urls import path

from .api import SettingDetailView, SettingListView

urlpatterns = [
    path("settings/", SettingListView.as_view(), name="settings"),
    path("settings/<str:key>/", SettingDetailView.as_view(), name="setting-detail"),
]
