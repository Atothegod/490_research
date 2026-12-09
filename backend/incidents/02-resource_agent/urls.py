from django.urls import path

from . import api

urlpatterns = [
    path("resource-plans/<int:draft_id>/status/", api.resource_plan_status, name="resource_plan_status"),
    path("resource-plans/", api.resource_plan_documents, name="resource_plan_documents"),
    path("resource-plans/<int:draft_id>/", api.resource_plan_document, name="resource_plan_document"),
    path("api/allocation-proposal/<int:incident_id>/", api.allocation_proposal_api, name="allocation_proposal"),
    path("api/resource-agent/v1/plan/", api.area_allocation_plan_api, name="area_allocation_plan"),
    path("api/resource-agent/v2/plan/", api.area_allocation_plan_v2_api, name="area_allocation_plan_v2"),
]
