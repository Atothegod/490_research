from django.urls import path
from . import views

urlpatterns = [
    path("", views.chat_page, name="chat"),
    path("api/chat/", views.chat_api, name="chat_api"),
    path("api/allocation-proposal/<int:incident_id>/", views.allocation_proposal_api, name="allocation_proposal"),
    path("api/resource-agent/v1/plan/", views.area_allocation_plan_api, name="area_allocation_plan"),
    path("api/resource-agent/v2/plan/", views.area_allocation_plan_v2_api, name="area_allocation_plan_v2"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("taxonomy/", views.taxonomy_page, name="taxonomy"),
    path("api/taxonomy/", views.taxonomy_api, name="taxonomy_api"),
    path("api/taxonomy-runs/<int:run_id>/action/", views.taxonomy_run_action, name="taxonomy_run_action"),
    path("api/taxonomy-runs/<int:run_id>/", views.taxonomy_run_detail, name="taxonomy_run_detail"),
    path("webhooks/line/", views.line_webhook, name="line_webhook"),
]
