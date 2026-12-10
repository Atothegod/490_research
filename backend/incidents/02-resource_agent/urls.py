from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path, reverse_lazy

from . import api, operations

urlpatterns = [
    path("dashboard/", operations.dashboard, name="dashboard"),
    path("dashboard/login/", LoginView.as_view(
        template_name="incidents/operations_login.html", next_page=reverse_lazy("dashboard"),
        redirect_authenticated_user=True,
    ), name="dashboard_login"),
    path("dashboard/logout/", LogoutView.as_view(next_page=reverse_lazy("dashboard_login")), name="dashboard_logout"),
    path("dashboard/plans/", operations.create_province_plan, name="dashboard_plan_create"),
    path("dashboard/inventory/", operations.inventory, name="dashboard_inventory"),
    path("dashboard/documents/", operations.documents, name="dashboard_documents"),
    path("dashboard/plans/<int:pk>/", operations.operations_document, name="dashboard_plan_document"),
    path("dashboard/plans/<int:pk>/status/", operations.change_province_plan, name="dashboard_plan_status"),
    path("dashboard/plans/<int:pk>/progress/", operations.plan_progress, name="dashboard_plan_progress"),
    path("resource-plans/<int:draft_id>/status/", api.resource_plan_status, name="resource_plan_status"),
    path("resource-plans/", api.resource_plan_documents, name="resource_plan_documents"),
    path("resource-plans/<int:draft_id>/", api.resource_plan_document, name="resource_plan_document"),
    path("api/allocation-proposal/<int:incident_id>/", api.allocation_proposal_api, name="allocation_proposal"),
    path("api/resource-agent/v1/plan/", api.area_allocation_plan_api, name="area_allocation_plan"),
    path("api/resource-agent/v2/plan/", api.area_allocation_plan_v2_api, name="area_allocation_plan_v2"),
]
