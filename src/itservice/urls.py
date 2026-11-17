from django.urls import path

from . import reports, views

app_name = "itservice"

urlpatterns = [
    path("reports/service/", reports.service_report, name="service_report"),
    path("assets/", views.asset_list, name="asset_list"),
    path("assets/options/", views.asset_options, name="asset_options"),
    path("assets/<int:asset_id>/", views.asset_detail, name="asset_detail"),
]
