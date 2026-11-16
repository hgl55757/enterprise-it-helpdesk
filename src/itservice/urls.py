from django.urls import path

from . import views

app_name = "itservice"

urlpatterns = [
    path("assets/", views.asset_list, name="asset_list"),
    path("assets/options/", views.asset_options, name="asset_options"),
    path("assets/<int:asset_id>/", views.asset_detail, name="asset_detail"),
]
