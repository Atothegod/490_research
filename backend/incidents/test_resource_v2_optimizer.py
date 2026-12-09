from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from importlib import import_module
import re
from unittest.mock import Mock, patch

import requests
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from .models import Conversation, Incident, Resource


V2 = "incidents.02-resource_agent.v2"
schemas = import_module(f"{V2}.schemas")
optimizer = import_module(f"{V2}.optimizer")
service = import_module(f"{V2}.service")
URL = "/api/resource-agent/v2/plan/"
PUMP = "เครื่องสูบน้ำ"
GENERATOR = "เครื่องกำเนิดไฟฟ้า"
KITS = "ถุงยังชีพ"
WATER = "น้ำดื่ม"


@override_settings(
    RESOURCE_V2_OPTIMIZER_ENABLED=True,
    RESOURCE_V2_OSRM_URL="http://routing.internal:5000",
    RESOURCE_V2_WAREHOUSE_BY_RESOURCE={},
    RESOURCE_V2_CARGO_WEIGHTS=[],
    RESOURCE_V2_CARGO_VEHICLES=[],
)
class ResourceV2OptimizerTests(TestCase):
    def setUp(self):
        self.client.post("/login/staff/", {"code": "demo"})
        Resource.objects.all().delete()  # Migrations contain demo inventory.
        self.now = timezone.now()
        self.route_costs = {}
        self.routes = self.start_patch(requests.Session, "get", side_effect=self.table)
        self.extract = self.start_patch(service, "extract_assessments", return_value=[])
        self.start_patch(service, "review_plan",
                         return_value=schemas.PlanReview(executive_summary="review"))
        self.start_patch(timezone, "now", return_value=self.now)

    def start_patch(self, target, attribute, **kwargs):
        patcher = patch.object(target, attribute, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def table(self, url, params, timeout, allow_redirects):
        self.assertTrue(url.startswith("http://routing.internal:5000/table/v1/driving/"))
        self.assertFalse(allow_redirects)
        self.assertEqual(params["annotations"], "duration,distance")
        coordinates = [tuple(map(float, pair.split(","))) for pair in url.split("/driving/")[1].split(";")]
        sources = [coordinates[int(i)] for i in params["sources"].split(";")]
        destinations = [coordinates[int(i)] for i in params["destinations"].split(";")]
        rows = [[self.route_costs.get((origin[0], dest[0]), (120, 4000)) for dest in destinations]
                for origin in sources]
        return Mock(status_code=200, **{"json.return_value": {
            "code": "Ok", "durations": [[pair[0] for pair in row] for row in rows],
            "distances": [[pair[1] for pair in row] for row in rows],
        }})

    def incident(self, *, kind=PUMP, quantity=1, priority="HIGH", longitude="100.1", age=30,
                 province="สงขลา", amphoe="หาดใหญ่", tambon="คอหงส์", constraints=None):
        return Incident.objects.create(
            conversation=Conversation.objects.create(), problem="test report", priority=priority,
            inferred_resource=kind, qty_needed=quantity, latitude=7, longitude=Decimal(longitude),
            reported_at=self.now - timedelta(minutes=age), province=province, amphoe=amphoe, tambon=tambon,
            access_constraints=constraints or [],
        )

    def stock(self, id, *, kind=PUMP, quantity=1, unit="เครื่อง", longitude="100.2", status="Available",
              **transport_fields):
        return Resource.objects.create(
            resource_id=id, resource_name=kind, quantity=quantity, unit=unit, status=status,
            latitude=7, longitude=Decimal(longitude), province="พัทลุง", amphoe="เมือง", tambon="ทดสอบ",
            **transport_fields,
        )

    def assessment(self, incident, *demands, priority="HIGH"):
        return schemas.IncidentAssessment(
            incident_id=incident.id, mission_type="RELIEF", situation_summary="test",
            inferred_priority=priority, confidence=1, demands=[
                schemas.ResourceDemand(resource_type=kind, quantity=qty, unit=unit, basis="record", confidence=1)
                for kind, qty, unit in demands
            ],
        )

    def plan(self, *incidents, level="selection", value="selected"):
        response = self.client.post(URL, {"incident_ids": [i.id for i in incidents],
                                          "scope": {"level": level, "value": value}},
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_dashboard_token_allows_draft_with_csrf_checks_enabled(self):
        case = self.incident()
        self.stock("S")
        browser = Client(enforce_csrf_checks=True)
        browser.get("/login/staff/")
        login = browser.post("/login/staff/", {
            "code": "demo", "csrfmiddlewaretoken": browser.cookies["csrftoken"].value,
        })
        self.assertRedirects(login, "/dashboard/", fetch_redirect_response=False)
        page = browser.get("/dashboard/")
        self.assertEqual(page.status_code, 200)
        rendered = re.search(
            rb'id="area-plan-csrf"[^>]*><input[^>]*name="csrfmiddlewaretoken" value="([a-zA-Z0-9]+)"',
            page.content,
        )
        self.assertIsNotNone(rendered)
        token = rendered.group(1).decode()
        self.assertIn("csrftoken", browser.cookies)
        body = {"incident_ids": [case.id]}
        rejected = browser.post(URL, body, content_type="application/json", HTTP_X_CSRFTOKEN="a" * 64)
        self.assertEqual(rejected.status_code, 403)
        draft = browser.post(URL, body, content_type="application/json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(draft.status_code, 200)
        self.assertEqual(draft.json()["optimization"]["status"], "OPTIMAL")

    def test_zone_selection_outside_warehouse_multi_need_split_and_units(self):
        inside = self.incident(quantity=3)
        wrong_tambon = self.incident(tambon="คลองแห")
        wrong_amphoe = self.incident(amphoe="สะเดา", tambon="ปาดังเบซาร์")
        wrong_province = self.incident(province="พัทลุง", amphoe="เมือง", tambon="คูหาสวรรค์")
        self.extract.return_value = [self.assessment(inside, (PUMP, 3, "เครื่อง"), (GENERATOR, 1, "เครื่อง"))]
        first = self.stock("EXT-A", quantity=1)
        self.stock("EXT-B", quantity=2)
        self.stock("EXT-G", kind=GENERATOR)
        self.stock("WRONG-UNIT", quantity=20, unit="ชุด")
        self.stock("ASSIGNED", quantity=20, status="Assigned")
        self.stock("OTHER-STATUS", quantity=20, status="Maintenance")
        cases = (inside, wrong_tambon, wrong_amphoe, wrong_province)

        for level, value, count in (("province", "สงขลา", 3), ("amphoe", "หาดใหญ่", 2),
                                    ("tambon", "คอหงส์", 1)):
            with self.subTest(level=level):
                draft = self.plan(*cases, level=level, value=value)
                self.assertEqual(draft["incident_count"], count)
        draft = self.plan(*cases, level="tambon", value="คอหงส์")
        self.assertEqual(draft["optimization"]["status"], "OPTIMAL")
        self.assertEqual(draft["unmet"], [])
        self.assertEqual({s["resource_id"] for s in draft["dispatch_steps"]}, {"EXT-A", "EXT-B", "EXT-G"})
        self.assertEqual(len({s["need_id"] for s in draft["dispatch_steps"]}), 2)
        self.assertEqual(draft["total_allocated"], 4)
        pump = next(row for row in draft["optimization"]["stock_check"] if row["resource_name"] == PUMP)
        self.assertEqual((pump["required_qty"], pump["available_qty"], pump["stock_gap_qty"]), (3, 3, 0))
        self.assertEqual(first.province, "พัทลุง")
        first.refresh_from_db()
        self.assertEqual(first.quantity, 1)

    def test_priority_cannot_be_downgraded_and_llm_can_escalate(self):
        low = self.incident(priority="LOW", age=100, longitude="100.1")
        high = self.incident(priority="HIGH", age=90, longitude="100.3")
        reported_critical = self.incident(priority="CRITICAL", age=60, longitude="100.4")
        escalated = self.incident(priority="LOW", age=45, longitude="100.5")
        self.extract.return_value = [self.assessment(reported_critical, (PUMP, 1, "เครื่อง"), priority="LOW"),
                                     self.assessment(escalated, (PUMP, 1, "เครื่อง"), priority="CRITICAL")]
        self.stock("S", quantity=2)
        draft = self.plan(low, high, reported_critical, escalated)
        self.assertEqual({s["incident_id"] for s in draft["dispatch_steps"]}, {reported_critical.id, escalated.id})
        self.assertTrue(all(s["priority"] == "CRITICAL" for s in draft["dispatch_steps"]))
        self.assertEqual({row["reason_code"] for row in draft["unmet"]}, {"INSUFFICIENT_STOCK"})
        self.assertEqual(draft["optimization"]["objectives"]["fulfillment_critical"], "2")

    def test_normalized_fulfillment_then_wait_then_time_then_distance(self):
        big = self.incident(quantity=4, age=120, longitude="100.1")
        small = self.incident(longitude="100.3")
        self.stock("ONLY")
        self.route_costs = {(100.2, 100.1): (30, 200), (100.2, 100.3): (60, 300)}

        def winner():
            return self.plan(big, small)["dispatch_steps"][0]

        self.assertEqual(winner()["incident_id"], small.id)  # 1/1 beats 1/4.
        big.qty_needed = 1
        big.save(update_fields=["qty_needed"])
        self.route_costs = {(100.2, 100.1): (60, 300), (100.2, 100.3): (30, 200)}
        picked = winner()
        self.assertEqual((picked["incident_id"], picked["waiting_seconds"]), (big.id, 7200))
        big.reported_at = small.reported_at
        big.save(update_fields=["reported_at"])
        self.route_costs[(100.2, 100.3)] = (30, 500)
        self.assertEqual(winner()["incident_id"], small.id)
        self.route_costs[(100.2, 100.3)] = (60, 500)
        self.assertEqual(winner()["incident_id"], big.id)

    def test_osrm_outage_returns_straight_line_diagnostic_without_dispatch(self):
        case = self.incident()
        self.stock("S")
        self.routes.side_effect = requests.Timeout()
        draft = self.plan(case)
        self.assertEqual(draft["total_allocated"], 0)
        self.assertEqual(draft["optimization"]["routing_status"], "UNAVAILABLE")
        unmet = draft["unmet"][0]
        self.assertEqual(unmet["reason_code"], "NO_VALID_ROUTE")
        self.assertGreater(unmet["route_options"][0]["straight_line_km"], 0)

    def test_null_route_and_truck_restriction(self):
        no_route = self.incident()
        blocked = self.incident(kind="รถบรรทุกน้ำ", constraints=["CONSTRAINT_NO_TRUCK"])
        self.stock("P")
        self.stock("T", kind="รถบรรทุกน้ำ", unit="คัน")
        self.route_costs[(100.2, 100.1)] = (None, None)
        draft = self.plan(no_route, blocked)
        self.assertFalse(draft["dispatch_steps"])
        self.assertEqual({row["route_options"][0]["reason_code"] for row in draft["unmet"]},
                         {"NO_OSRM_ROUTE", "ACCESS_RESTRICTED"})
        self.assertEqual(self.routes.call_count, 1)

    def test_fixed_and_unsupported_travel_modes_do_not_call_osrm(self):
        boat = self.incident(kind="เรือท้องแบน")
        air = self.incident(kind="ชุดปฏิบัติการเคลื่อนที่เร็ว/อากาศ")
        shelter = self.incident(kind="ศูนย์พักพิงชั่วคราว")
        self.stock("B", kind="เรือท้องแบน", unit="ลำ")
        self.stock("A", kind="ชุดปฏิบัติการเคลื่อนที่เร็ว/อากาศ", unit="ชุด")
        self.stock("F", kind="ศูนย์พักพิงชั่วคราว", unit="แห่ง", status="Assigned")
        draft = self.plan(boat, air, shelter)
        reasons = {row["incident_id"]: row["reason_code"] for row in draft["unmet"]}
        self.assertEqual(reasons, {boat.id: "UNSUPPORTED_MODE", air.id: "UNSUPPORTED_MODE",
                                   shelter.id: "FIXED_SERVICE"})
        self.routes.assert_not_called()

    def test_shelter_recommends_nearest_available_without_dispatch_or_reservation(self):
        case = self.incident(kind="ศูนย์พักพิงชั่วคราว")
        another = self.incident(kind="ศูนย์พักพิงชั่วคราว", longitude="100.12")
        farther = self.stock("FAR", kind="ศูนย์พักพิงชั่วคราว", unit="แห่ง", longitude="100.7")
        nearest = self.stock("NEAR", kind=farther.resource_name, unit="แห่ง", longitude="100.2")
        self.stock("CLOSED", kind=farther.resource_name, unit="แห่ง", longitude="100.11", status="Assigned")
        for optimizer_enabled in (True, False):
            with self.settings(RESOURCE_V2_OPTIMIZER_ENABLED=optimizer_enabled):
                draft = self.plan(case, another)
            suggestions = draft["shelter_recommendations"]
            self.assertEqual({s["incident_id"] for s in suggestions}, {case.id, another.id})
            self.assertEqual({s["resource_id"] for s in suggestions}, {"NEAR"})
            self.assertEqual({s["status"] for s in suggestions}, {"PENDING_CAPACITY_CHECK"})
            self.assertTrue(all(s["straight_line_km"] > 0 for s in suggestions))
            self.assertTrue(all("รอตรวจสอบที่ว่าง" in t["allocation_reason"] for t in draft["decision_traces"]))
            self.assertEqual(draft["unmet"], [])
            self.assertEqual(draft["dispatch_steps"], [])
        nearest.refresh_from_db()
        self.assertEqual(nearest.quantity, 1)
        self.routes.assert_not_called()

    @override_settings(
        RESOURCE_V2_WAREHOUSE_BY_RESOURCE={"K": "W", "WATER": "W"},
        RESOURCE_V2_CARGO_WEIGHTS=[
            {"resource_type": KITS, "unit": "ชุด", "weight_kg": 2},
            {"resource_type": WATER, "unit": "แพ็ก", "weight_kg": 3},
        ],
        RESOURCE_V2_CARGO_VEHICLES=[{"vehicle_id": "V1", "warehouse_id": "W", "capacity_kg": 5}],
    )
    def test_shared_cargo_capacity_trip_cost_and_vehicle_competition(self):
        older = self.incident(kind=KITS, age=120)
        newer = self.incident(kind=KITS, longitude="100.3", age=30)
        self.extract.return_value = [self.assessment(i, (KITS, 1, "ชุด"), (WATER, 1, "แพ็ก"))
                                     for i in (older, newer)]
        self.stock("K", kind=KITS, quantity=4, unit="ชุด")
        self.stock("WATER", kind=WATER, quantity=4, unit="แพ็ก")
        draft = self.plan(older, newer)
        self.assertEqual(draft["total_allocated"], 2)
        self.assertEqual({s["incident_id"] for s in draft["dispatch_steps"]}, {older.id})
        self.assertEqual({s["trip_id"] for s in draft["dispatch_steps"]}, {"V1"})
        trip, = draft["optimization"]["cargo_trips"]
        self.assertEqual((trip["load_kg"], trip["capacity_kg"], len(trip["loads"])), (5, 5, 2))
        self.assertEqual(draft["optimization"]["objectives"]["travel_seconds"], 120)
        self.assertEqual(draft["optimization"]["objectives"]["travel_meters"], 4000)
        self.assertEqual({row["reason_code"] for row in draft["unmet"]}, {"INSUFFICIENT_TRANSPORT"})

        with self.settings(RESOURCE_V2_CARGO_VEHICLES=[{"vehicle_id": "V1", "warehouse_id": "W",
                                                       "capacity_kg": 4}]):
            limited = self.plan(older)
        self.assertEqual(limited["total_allocated"], 1)
        self.assertEqual(limited["unmet"][0]["reason_code"], "INSUFFICIENT_TRANSPORT")

    def test_missing_cargo_data_and_water_truck_counted_as_vehicle(self):
        kits = self.incident(kind=KITS)
        water_truck = self.incident(kind="รถบรรทุกน้ำ")
        self.stock("K", kind=KITS, unit="ชุด")
        self.stock("T", kind="รถบรรทุกน้ำ", unit="คัน")
        draft = self.plan(kits, water_truck)
        self.assertEqual(draft["unmet"][0]["reason_code"], "NO_CARGO_WEIGHT")
        self.assertEqual([(s["resource_id"], s["quantity"], s["unit"]) for s in draft["dispatch_steps"]],
                         [("T", 1, "คัน")])
        with self.settings(RESOURCE_V2_CARGO_WEIGHTS=[{"resource_type": KITS, "unit": "ชุด", "weight_kg": 2}]):
            draft = self.plan(kits)
        self.assertEqual(draft["unmet"][0]["reason_code"], "INSUFFICIENT_TRANSPORT")

    @override_settings(
        RESOURCE_V2_WAREHOUSE_BY_RESOURCE={"PUMPS": "W", "TRUCK": "W", "BOAT": "W"},
    )
    def test_database_capacity_and_item_weight_plan_one_trip_and_reserve_stock(self):
        case = self.incident(quantity=2)
        vehicle_request = self.incident(kind="รถยกสูง", priority="LOW")
        self.stock("PUMPS", quantity=2, weight_kg_per_unit=Decimal("80.500"))
        truck = self.stock("TRUCK", kind="รถยกสูง", unit="คัน",
                           transport_mode="ROAD", payload_kg_per_unit=200)
        self.stock("BOAT", kind="เรือท้องแบน", unit="ลำ", transport_mode="WATER",
                   payload_kg_per_unit=600)

        draft = self.plan(case, vehicle_request)
        self.assertEqual(draft["total_allocated"], 2)
        trip, = draft["optimization"]["cargo_trips"]
        self.assertEqual((trip["vehicle_resource_id"], trip["capacity_kg"], trip["load_kg"]),
                         ("TRUCK", 200, 161))
        self.assertEqual(draft["dispatch_steps"][0]["trip_id"], trip["trip_id"])
        self.assertEqual(draft["unmet"][0]["reason_code"], "INSUFFICIENT_STOCK")
        vehicle_stock = next(x for x in draft["stock_summary"] if x["resource_name"] == "รถยกสูง")
        self.assertEqual((vehicle_stock["transport_reserved"], vehicle_stock["remaining"]), (1, 0))
        truck.refresh_from_db()
        self.assertEqual(truck.quantity, 1)

        truck.payload_kg_per_unit = 100
        truck.save(update_fields=["payload_kg_per_unit"])
        draft = self.plan(case)
        self.assertEqual(draft["total_allocated"], 1)
        self.assertEqual(draft["unmet"][0]["reason_code"], "INSUFFICIENT_TRANSPORT")

        truck.quantity = 2
        truck.save(update_fields=["quantity"])
        draft = self.plan(case)
        self.assertEqual(draft["total_allocated"], 2)
        self.assertEqual(len(draft["optimization"]["cargo_trips"]), 2)

    def test_unweighed_equipment_is_a_stock_proposal_without_trip(self):
        case = self.incident()
        self.stock("PUMPS")
        draft = self.plan(case)
        step, = draft["dispatch_steps"]
        self.assertIsNone(step["trip_id"])
        self.assertIn("ยังยืนยันเที่ยวขนส่งไม่ได้", step["reason"])
        self.assertFalse(draft["optimization"]["cargo_trips"])

    @override_settings(RESOURCE_V2_WAREHOUSE_BY_RESOURCE={"KITS": "W", "WATER-TRUCK": "W"},
                       RESOURCE_V2_CARGO_WEIGHTS=[{"resource_type": KITS, "unit": "ชุด", "weight_kg": 1}])
    def test_database_weight_overrides_config_and_tanker_cannot_carry_general_cargo(self):
        case = self.incident(kind=KITS, quantity=2)
        self.stock("KITS", kind=KITS, unit="ชุด", quantity=2, weight_kg_per_unit=6)
        self.stock("WATER-TRUCK", kind="รถบรรทุกน้ำ", unit="คัน", transport_mode="ROAD",
                   payload_kg_per_unit=20)
        draft = self.plan(case)
        self.assertEqual(draft["unmet"][0]["reason_code"], "INSUFFICIENT_TRANSPORT")
        with self.settings(RESOURCE_V2_CARGO_VEHICLES=[{"vehicle_id": "V", "warehouse_id": "W",
                                                       "capacity_kg": 10}]):
            draft = self.plan(case)
        self.assertEqual(draft["total_allocated"], 1)
        self.assertEqual(draft["optimization"]["cargo_trips"][0]["load_kg"], 6)

    def test_database_rejects_nonpositive_weight_or_payload_without_mode(self):
        for values in ({"weight_kg_per_unit": 0}, {"payload_kg_per_unit": 10},
                       {"transport_mode": "ROAD", "payload_kg_per_unit": -1}):
            with self.subTest(values=values), self.assertRaises(IntegrityError), transaction.atomic():
                self.stock("INVALID", **values)

    def test_unproven_solver_result_is_reported_without_greedy_fallback(self):
        case = self.incident()
        self.stock("S")
        with patch.object(optimizer.cp_model.CpSolver, "Solve", return_value=optimizer.cp_model.FEASIBLE):
            draft = self.plan(case)
        self.assertEqual(draft["optimization"]["status"], "FEASIBLE")
        self.assertEqual(draft["optimization"]["failed_stage"], "fulfillment_high")
        self.assertEqual(draft["unmet"][0]["reason_code"], "SOLVER_NOT_OPTIMAL")
        self.assertFalse(draft["dispatch_steps"])

    def test_switch_runs_greedy_and_optimizer_on_same_scope(self):
        case = self.incident()
        self.stock("NEAR", longitude="100.2")
        self.stock("FAST", longitude="100.3")
        self.route_costs = {(100.2, 100.1): (120, 4000), (100.3, 100.1): (60, 8000)}
        optimized = self.plan(case)
        with self.settings(RESOURCE_V2_OPTIMIZER_ENABLED=False), patch.object(
            service, "road_route",
            return_value={"distance_km": 4, "duration_minutes": 2, "geometry": [], "source": "OSRM"},
        ):
            greedy = self.plan(case)
        self.assertEqual(optimized["dispatch_steps"][0]["resource_id"], "FAST")
        reason = optimized["decision_traces"][0]["allocation_reason"]
        self.assertIn("จากคลัง FAST", reason)
        self.assertIn("ใช้เวลาเดินทางน้อยที่สุดในตัวเลือกที่ส่งได้ (1 นาที)", reason)
        self.assertEqual(greedy["dispatch_steps"][0]["resource_id"], "NEAR")
        self.assertIsNone(greedy["optimization"])

    def test_decision_trace_distinguishes_only_stock_from_only_valid_route(self):
        case = self.incident()
        self.stock("ONLY")
        first = self.plan(case)["decision_traces"][0]["allocation_reason"]
        self.assertIn("มีสต็อกพร้อมส่งตรงชนิดและหน่วยที่คลังนี้แห่งเดียว", first)
        self.assertNotIn(f"I{case.id}-1", first)

        self.stock("BLOCKED", longitude="100.4")
        self.route_costs[(100.4, 100.1)] = (None, None)
        second = self.plan(case)["decision_traces"][0]["allocation_reason"]
        self.assertIn("มีของหลายคลัง แต่มีเส้นทางใช้ได้จากคลังนี้แห่งเดียว", second)

    def test_decision_trace_explains_split_stock(self):
        case = self.incident(quantity=2)
        self.stock("ONE")
        self.stock("TWO", longitude="100.4")
        trace = self.plan(case)["decision_traces"][0]["allocation_reason"]
        self.assertIn("จากคลัง ONE", trace)
        self.assertIn("จากคลัง TWO", trace)
        self.assertIn("แบ่งส่งจากหลายคลัง เพราะแต่ละคลังมีของไม่พอส่งครบ", trace)

    def test_exact_fractions_when_lcm_exceeds_cp_sat_int64(self):
        quantities = (37, 41, 43, 47, 53, 59, 61, 67, 71, 73, 79, 83, 89, 97)
        cases = [self.incident(quantity=qty) for qty in quantities]
        self.stock("ONLY")
        draft = self.plan(*cases)
        self.assertEqual(draft["optimization"]["status"], "OPTIMAL")
        self.assertEqual(draft["dispatch_steps"][0]["incident_id"], cases[0].id)
        self.assertEqual(Fraction(draft["optimization"]["objectives"]["fulfillment_high"]), Fraction(1, 37))
