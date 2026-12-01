from django.urls import path

from .views import (
    ChallengeDetailView,
    ChallengeListCreateView,
    ChallengeLogView,
    GardenToggleView,
    GardenView,
)

app_name = "challenges"

urlpatterns = [
    path("", ChallengeListCreateView.as_view(), name="list-create"),
    path("garden/", GardenView.as_view(), name="garden"),
    path("<int:pk>/", ChallengeDetailView.as_view(), name="detail"),
    path("<int:pk>/garden/", GardenToggleView.as_view(), name="garden-toggle"),
    path("<int:pk>/logs/<str:day>/", ChallengeLogView.as_view(), name="log"),
]
