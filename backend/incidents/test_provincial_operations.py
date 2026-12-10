from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Conversation, Incident, OperationsAssignment, Resource, ResourcePlanDraft

planner = import_module("incidents.02-resource_agent.v2.province_plan")
optimizer_service = import_module("incidents.02-resource_agent.v2.optimization_service")
schemas = import_module("incidents.02-resource_agent.v2.schemas")


@override_settings(
    RESOURCE_V2_WAREHOUSE_BY_RESOURCE={},
    RESOURCE_V2_CARGO_WEIGHTS=[],
    RESOURCE_V2_CARGO_VEHICLES=[],
    RESOURCE_V2_OSRM_URL="https://routing.invalid",
)
class ProvincialOperationsTests(TestCase):
    def setUp(self):
        Incident.objects.update(status=Incident.Status.RESOLVED)
        Resource.objects.update(status="Archived")

    def create_case(self, reference, *, minutes, latitude=7, amphoe="หาดใหญ่", tambon="คอหงส์"):
        return Incident.objects.create(
            conversation=Conversation.objects.create(), external_incident_id=reference,
            problem="ต้องการรถยกสูง", priority="HIGH", inferred_resource="รถยกสูง",
            qty_needed=1, province="สงขลา", amphoe=amphoe, tambon=tambon,
            latitude=latitude, longitude=100.47, reported_at=timezone.now() - timedelta(minutes=minutes),
        )

    def test_province_groups_cases_and_projects_within_stock(self):
        older = self.create_case("OLDER", minutes=90)
        recent = self.create_case("RECENT", minutes=5, tambon="บ้านพรุ")
        waiting = self.create_case("WAITING", minutes=10, latitude=None)
        resolved = self.create_case("RESOLVED", minutes=10)
        resolved.status = Incident.Status.RESOLVED
        resolved.save(update_fields=["status"])
        Resource.objects.create(resource_id="TRUCK-01", resource_name="รถยกสูง",
                                province="สงขลา", quantity=1, unit="คัน", status="Available",
                                latitude=7, longitude=100.46)
        draft = ResourcePlanDraft.objects.create(province="สงขลา", payload={})

        def test_roads(pairs, base_url):
            routing = import_module("incidents.02-resource_agent.v2.routing")
            return {pair: routing.RoadCost(120, 1000) for pair in pairs}, "OK"

        with (patch.object(planner, "road_table", side_effect=test_roads),
              patch.object(planner, "road_route", return_value={"source": "STRAIGHT_LINE"}),
              patch.object(planner, "review_plan", return_value=schemas.PlanReview(executive_summary="ตรวจยอดแล้ว")),
              patch.object(optimizer_service, "road_table", side_effect=test_roads)):
            planner.build_province_plan(draft)
        draft.refresh_from_db()
        cases = {row.incident_id: row for row in draft.case_results.all()}
        self.assertEqual(set(cases), {older.pk, recent.pk, waiting.pk})
        self.assertEqual(draft.payload["group_count"], 1)
        self.assertEqual(draft.payload["tambon_group_count"], 2)
        self.assertEqual(cases[older.pk].allocated, 1)
        self.assertEqual(cases[recent.pk].allocated, 0)
        self.assertEqual(cases[waiting.pk].outcome, "WAITING_PIN")
        self.assertEqual(list(draft.quotas.order_by("tambon").values_list(
            "tambon", "reserved_quantity", "allocated_quantity",
        )), [("", 1, 1), ("คอหงส์", 1, 1)])
        legs = cases[older.pk].dispatches[0]["legs"]
        self.assertEqual([leg["stage"] for leg in legs], ["province", "amphoe", "tambon"])
        self.assertEqual(legs[0]["destination"], legs[1]["origin"])
        self.assertEqual(legs[1]["destination"], legs[2]["origin"])

    @override_settings(RESOURCE_V2_OSRM_URL="")
    def test_ai_enriches_missing_demand_and_district_can_use_stock_overview(self):
        case = self.create_case("NEEDS-REVIEW", minutes=20)
        case.inferred_resource = ""
        case.qty_needed = None
        case.save(update_fields=["inferred_resource", "qty_needed"])
        Resource.objects.create(resource_id="TRUCK-01", resource_name="รถยกสูง",
                                province="สงขลา", quantity=1, unit="คัน", status="Available",
                                latitude=7, longitude=100.46)
        province = get_user_model().objects.create_superuser(username="publish-test")
        district = get_user_model().objects.create_user(username="district-overview")
        OperationsAssignment.objects.create(user=district, level="amphoe", amphoe="หาดใหญ่")
        draft = ResourcePlanDraft.objects.create(province="สงขลา", payload={}, created_by=province)
        assessment = SimpleNamespace(incident_id=case.pk, demands=[schemas.ResourceDemand(
            resource_type="รถยกสูง", unit="คัน", quantity=1, basis="ระบุรถยกสูงหนึ่งคัน", confidence=1,
        )])
        with (patch.object(planner, "extract_assessments", return_value=[assessment]) as agent,
              patch.object(planner, "review_plan", return_value=schemas.PlanReview(executive_summary="ตรวจยอดแล้ว"))):
            planner.build_province_plan(draft)
        agent.assert_called_once()
        self.assertTrue(agent.call_args.kwargs["for_province"])
        draft.refresh_from_db()
        self.assertEqual(draft.payload["plan_mode"], "stock_overview")
        self.assertEqual(draft.payload["demand_review"]["used"], 1)
        self.assertEqual(draft.payload["review"]["executive_summary"], "ตรวจยอดแล้ว")
        planned = draft.case_results.get(incident_id=case.pk)
        self.assertEqual((planned.proposed, planned.allocated, planned.dispatches), (1, 0, []))
        self.client.force_login(province)
        url = reverse("dashboard_plan_document", args=[draft.pk])
        self.assertContains(self.client.get(url), "เผยแพร่ภาพรวมให้อำเภอ")
        self.assertRedirects(
            self.client.post(reverse("dashboard_plan_status", args=[draft.pk]), {"action": "approve"}), url,
        )
        self.client.force_login(district)
        response = self.client.get(url)
        self.assertContains(response, "โควตาที่เสนอ")
        self.assertNotContains(response, "เล่นภาพแผน")

    def test_district_sees_only_approved_cases_in_assigned_area(self):
        actor = get_user_model().objects.create_user(username="district-test")
        OperationsAssignment.objects.create(user=actor, level="amphoe", amphoe="หาดใหญ่")
        visible = self.create_case("VISIBLE", minutes=15)
        hidden = self.create_case("HIDDEN", minutes=10, amphoe="เทพา")
        draft = ResourcePlanDraft.objects.create(province="สงขลา", payload={})
        for case in (visible, hidden):
            draft.case_results.create(incident_id=case.pk, reference=case.external_incident_id,
                                      amphoe=case.amphoe, tambon=case.tambon,
                                      priority=case.priority, outcome="UNALLOCATED")
        url = reverse("dashboard_plan_document", args=[draft.pk])
        self.client.force_login(actor)
        self.assertEqual(self.client.get(url).status_code, 404)
        draft.status = ResourcePlanDraft.Status.APPROVED
        draft.save(update_fields=["status"])
        response = self.client.get(url, {"amphoe": "เทพา", "tambon": "คอหงส์"})
        self.assertContains(response, "VISIBLE")
        self.assertNotContains(response, "HIDDEN")
        self.assertEqual(self.client.post(reverse("dashboard_plan_create")).status_code, 403)
        self.assertEqual(self.client.get(reverse("resource_plan_document", args=[draft.pk])).status_code, 302)

    def test_province_home_renders_and_creates_one_pending_draft(self):
        actor = get_user_model().objects.create_superuser(username="province-test")
        self.client.force_login(actor)
        self.assertEqual(self.client.get("/operations/").status_code, 404)
        self.assertContains(self.client.get(reverse("dashboard")), "จังหวัดสงขลา")
        session = self.client.session
        session["portal_role"] = "staff"
        session.save()
        dashboard = self.client.get(reverse("dashboard"), {"view": "map"})
        self.assertContains(dashboard, "ร่างแผนจังหวัด")
        self.assertContains(dashboard, "area-geometry-data")
        self.assertEqual(len(dashboard.context["area_geometry"]["features"]), 16)
        area = self.client.get(reverse("dashboard"), {"amphoe": "หาดใหญ่"})
        self.assertEqual({row["amphoe"] for row in area.context["district_resources"]}, {"หาดใหญ่"})
        self.assertTrue(all(row["tambon"] for row in area.context["district_resources"]))
        inventory = self.client.get(reverse("dashboard_inventory"))
        tab_inventory = self.client.get(reverse("dashboard"), {"tab": "inventory"})
        tab_documents = self.client.get(reverse("dashboard"), {"tab": "documents"})
        self.assertContains(tab_inventory, "Single Source of Truth")
        self.assertContains(tab_inventory, "?tab=inventory")
        self.assertContains(tab_documents, "เอกสารจัดสรรทรัพยากร")
        self.assertContains(tab_documents, "?tab=documents")
        self.assertNotContains(inventory, "ร่างแผนส่งให้อำเภอ")
        url = reverse("dashboard_plan_create")
        first = self.client.post(url)
        second = self.client.post(url)
        self.assertEqual(first.url, second.url)
        self.assertIn(reverse("dashboard") + "?plan=", first.url)
        draft = ResourcePlanDraft.objects.get(province="สงขลา")
        self.assertEqual(draft.created_by, actor)
        self.assertContains(self.client.get(first.url), "กำลังให้ Agent และ Optimization คำนวณแผน")
        self.assertContains(self.client.get(first.url), reverse("dashboard_plan_progress", args=[draft.pk]))
        self.assertEqual(self.client.get(reverse("dashboard_plan_progress", args=[draft.pk])).json()["state"], "QUEUED")
        self.assertContains(self.client.get(reverse("dashboard_documents")), "รอคำนวณ")

    def test_staged_approval_moves_central_stock_once_and_district_uses_receipt(self):
        self.create_case("STAGED", minutes=20)
        source = Resource.objects.create(
            resource_id="CENTRAL-DEMO", resource_name="รถยกสูง", unit="คัน", quantity=2,
            status="Available", province="สงขลา", amphoe="เมืองสงขลา", provincial_stock=True,
            latitude=7.2, longitude=100.57,
        )
        province = get_user_model().objects.create_superuser(username="transfer-test")
        district = get_user_model().objects.create_user(username="receiving-test")
        OperationsAssignment.objects.create(user=district, level="amphoe", amphoe="หาดใหญ่")
        parent = ResourcePlanDraft.objects.create(province="สงขลา", payload={"staged": True})
        routing = import_module("incidents.02-resource_agent.v2.routing")

        def test_roads(pairs, base_url):
            return {pair: routing.RoadCost(120, 1000) for pair in pairs}, "OK"

        def test_geometry(lon, lat, destination_lon, destination_lat, **kwargs):
            return {"source": "OSRM", "geometry": [[lon, lat], [destination_lon, destination_lat]]}

        with (patch.object(planner, "road_table", side_effect=test_roads),
              patch.object(optimizer_service, "road_table", side_effect=test_roads),
              patch.object(planner, "road_route", side_effect=test_geometry),
              patch.object(planner, "review_plan", return_value=schemas.PlanReview(executive_summary="ทดสอบ"))):
            planner.build_province_plan(parent)
            self.assertEqual(parent.case_results.get().allocated, 0)
            self.assertEqual(parent.quotas.get().tambon, "")
            self.client.force_login(province)
            view = self.client.get(reverse("dashboard_plan_document", args=[parent.pk]), {"map": 1}, follow=True)
            self.assertEqual([route["stage"] for route in view.context["plan_routes"]], ["province"])
            approve = reverse("dashboard_plan_status", args=[parent.pk])
            for _ in range(2):
                self.assertEqual(self.client.post(approve, {"action": "approve"}).status_code, 302)
            source.refresh_from_db()
            self.assertEqual(source.quantity, 1)
            receipt = parent.quotas.get().receipt
            self.assertEqual((receipt.amphoe, receipt.quantity), ("หาดใหญ่", 1))

            self.client.force_login(district)
            response = self.client.post(reverse("dashboard_plan_create"),
                                        {"district": "หาดใหญ่", "parent": parent.pk})
            self.assertEqual(response.status_code, 302)
            child = ResourcePlanDraft.objects.get(parent=parent)
            planner.build_province_plan(child)
            dispatch, = child.case_results.get().dispatches
            self.assertEqual(dispatch["stock_id"], receipt.resource_id)
            self.assertEqual([leg["stage"] for leg in dispatch["legs"]], ["amphoe", "tambon"])
