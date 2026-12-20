from django.urls import path

from .views import GrowthReportView


app_name = "reports"


urlpatterns = [
    path(
        "growth/",
        GrowthReportView.as_view(),
        name="growth",
    ),
]