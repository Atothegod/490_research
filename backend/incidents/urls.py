from django.urls import include, path
from . import access, views

urlpatterns = [
    path("", access.landing, name="landing"),
    path("login/citizen/", access.role_login, {"role": "citizen"}, name="citizen_login"),
    path("login/staff/", access.role_login, {"role": "staff"}, name="staff_login"),
    path("logout/", access.logout, name="portal_logout"),
    path("", include("incidents.01-citizen_agent.urls")),
    path("", include("incidents.02-resource_agent.urls")),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("shelters/", views.shelters, name="shelters"),
    path("shelter-logo.png", views.shelter_logo, name="shelter_logo"),
    path("shelter-logo.svg", views.shelter_logo, name="shelter_logo_svg"),
    path("taxonomy/", views.taxonomy_page, name="taxonomy"),
    path("api/taxonomy/", views.taxonomy_api, name="taxonomy_api"),
    path("api/taxonomy-runs/<int:run_id>/action/", views.taxonomy_run_action, name="taxonomy_run_action"),
    path("api/taxonomy-runs/<int:run_id>/", views.taxonomy_run_detail, name="taxonomy_run_detail"),
]
