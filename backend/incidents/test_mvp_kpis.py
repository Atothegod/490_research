"""Reproducible HTTP pilot for the four MVP KPIs on Django's test database."""

import asyncio
import json
import logging
import os
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from threading import Barrier, Lock, Thread
from time import perf_counter, sleep
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import requests
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.test import LiveServerTestCase, override_settings
from django.utils import timezone

from .admin_geography import incident_area
from .models import Conversation, Incident, Message, Resource, ResourcePlanDraft
from .resource_catalog import RESOURCE_CATALOG


chat_api = import_module("incidents.01-citizen_agent.api")
planner = import_module("incidents.02-resource_agent.v2.service")
TRUCK = "รถยกสูง"
UNIT = RESOURCE_CATALOG[TRUCK]
DISTRICT = "หาดใหญ่"
PROVINCE = "สงขลา"
HAT_YAI_CENTERS = ((7.00633, 100.472435), (7.06053, 100.474165), (6.975, 100.483))
# Seconds from the first user message of the reference case, ending at confirmed_at.
# These are timestamps only. No reference message text is copied into the fixture.
REFERENCE_USER_OFFSETS = (
    0, 20.077, 46.750, 64.996, 83.584, 92.051, 99.519, 142.103,
    184.972, 196.102, 214.609, 270.058, 282.644, 322.179, 324.305,
)
INTAKE_TIMEOUT_SECONDS = 30


def hat_yai_point(index):
    lat, lon = HAT_YAI_CENTERS[index % len(HAT_YAI_CENTERS)]
    offset = index // len(HAT_YAI_CENTERS)
    return round(lat + ((offset // 32) % 32 - 15) * .000025, 7), round(lon + (offset % 32 - 15) * .000025, 7)


def intake_script(index, critical, profile="complete", *, human_pace=False):
    locations = (
        ("ตรอกริมคลองจำลอง", "น้ำไหลจากคลองเข้าบ้านเมื่อคืน", "หน้าศาลาชุมชนจำลอง"),
        ("ซอยตลาดจำลอง", "น้ำเอ่อหน้าร้านตั้งแต่เช้า ตอนนี้สูงถึงเข่า", "ฝั่งตรงข้ามตลาดจำลอง"),
        ("ชุมชนท้ายซอยจำลอง", "ฝนตกหนัก น้ำท่วมถนน รถเล็กออกไม่ได้", "ข้างประตูโรงเรียนจำลอง"),
    )
    street, event, landmark = locations[index % len(locations)]
    lat, lon = hat_yai_point(index)
    tambon = incident_area(lat, lon)["tambon"]
    household = "มีผู้ป่วยติดเตียง 1 คนและผู้ดูแล 1 คน" if critical else "มีผู้ใหญ่ 2 คน ไม่มีผู้เปราะบาง"
    need = "ขอรถยกสูง 2 คัน" if critical else "ขอรถยกสูง 1 คัน"
    turns = [
        ("first_message", {"message": "ช่วยด้วยค่ะ" if index % 2 == 0 else "ขอแจ้งเหตุหน่อยครับ"}),
        ("event_details", {"message": f"{event} อยู่{street} ต.{tambon} อ.หาดใหญ่ จ.สงขลา จุดแจ้งจำลอง {index}"}),
        ("people", {"message": household}),
        ("access", {"message": "ทางเข้าหลักมีน้ำขัง รถเล็กผ่านไม่ได้ แต่ถนนใหญ่ด้านหน้าโล่งค่ะ"}),
        ("need", {"message": f"{need} ช่วยรับคนออกไปที่จุดปลอดภัยค่ะ"}),
        ("landmark", {"message": (
            f"จุดสังเกตคือ{landmark} โทรศัพท์ส่งหมุดไม่ได้ค่ะ"
            if profile == "missing_pin" else f"จุดสังเกตคือ{landmark} พิกัดมือถืออยู่ตรงจุดเกิดเหตุค่ะ"
        )}),
    ]
    if human_pace:
        turns.extend([
            ("update_water", {"message": "ระดับน้ำยังสูงอยู่ค่ะ น้ำเข้าถึงทางหน้าบ้านแล้ว"}),
            ("secondary_access", {"message": "ถ้าเข้าจากถนนใหญ่ให้มาทางปากซอยด้านหน้าค่ะ"}),
            ("safe_location", {"message": "ตอนนี้ทุกคนรออยู่บนชั้นสองค่ะ"}),
            ("household_check", {"message": f"ขอทวนจำนวนคนค่ะ {household}"}),
            ("nearby_obstacle", {"message": "ตรงหน้าซอยมีรถจอดอยู่หนึ่งคัน เหลือทางด้านขวาค่ะ"}),
            ("contact_update", {"message": "โทรศัพท์ยังใช้ได้ จะรออ่านข้อความในแชตนี้ค่ะ"}),
            ("need_check", {"message": f"ขอยืนยันประเภทที่ต้องการก่อนนะคะ {need}"}),
            ("landmark_check", {"message": (
                f"จุดสังเกตยังเป็น{landmark} แต่ยังส่งหมุดไม่ได้ค่ะ"
                if profile == "missing_pin" else f"เช็กอีกครั้ง จุดเกิดเหตุอยู่บริเวณ{landmark}ค่ะ"
            )}),
        ])
    if profile not in ("missing_pin", "stop_before_confirmation"):
        confirmation = {
            "message": f"ยืนยันแจ้งเหตุ {event} ที่{street} {landmark} {household} {need}",
            "latitude": lat, "longitude": lon,
            "location_hint": landmark, "incident_pin": True, "confirmed_voice_incident": True,
        }
        turns.append(("confirmation", confirmation))
        if profile == "stop_after_confirmation":
            turns.append(("retry_confirmation", confirmation))
    return turns


def transcript_turn(stage, payload, response):
    return {
        "stage": stage, "message": payload["message"],
        "coordinates": [payload["latitude"], payload["longitude"]] if "latitude" in payload else None,
        "confirmation": payload.get("confirmed_voice_incident", False),
        "reply": response.get("reply") if response else None,
        "action": response.get("action") if response else None,
        "incident_id": response.get("incident_id") if response else None,
    }


def percentiles(samples):
    if not samples:
        return {"n": 0, "p50": None, "p95": None}
    ordered = sorted(samples)

    def interpolated(fraction):
        index = fraction * (len(ordered) - 1)
        lower = int(index)
        upper = min(lower + 1, len(ordered) - 1)
        return round(ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower), 4)

    return {"n": len(samples), "p50": interpolated(.5), "p95": interpolated(.95)}


def priority_order_metrics(cases, plan, shared_stock_id, *, route_available):
    """Check draft order and stock priority independently using expected case priorities."""
    priorities = {case.get("incident_id"): case["priority"] for case in cases}
    first_case_order = {}
    stock_units = Counter()
    for step in sorted(plan["dispatch_steps"], key=lambda step: step["order"]):
        incident_id = step["incident_id"]
        priority = priorities[incident_id]
        first_case_order.setdefault(incident_id, priority)
        if step["resource_id"] == shared_stock_id and (step["resource_name"], step["unit"]) == (TRUCK, UNIT):
            stock_units[priority] += step["quantity"]

    ordered_priorities = list(first_case_order.values())
    critical_dispatched = ordered_priorities.count("CRITICAL")
    high_dispatched = ordered_priorities.count("HIGH")
    comparable = bool(critical_dispatched and high_dispatched)
    first_high = ordered_priorities.index("HIGH") if comparable else None
    critical_requested = sum(case["quantity"] for case in cases if case["priority"] == "CRITICAL")
    critical_shortage = max(0, critical_requested - stock_units["CRITICAL"])
    # In this fixture all confirmed cases request the same unit from one stock row,
    # and a routable scene makes that stock reachable for all of them.
    competing = route_available and all(case.get("incident_id") for case in cases) and critical_shortage > 0
    return {
        "critical_dispatched": critical_dispatched, "high_dispatched": high_dispatched,
        "first_high_case_rank": first_high + 1 if comparable else None,
        "critical_before_first_high": ordered_priorities[:first_high].count("CRITICAL") if comparable else None,
        "high_before_critical_pairs": sum(
            ordered_priorities[:index].count("HIGH")
            for index, priority in enumerate(ordered_priorities) if priority == "CRITICAL"
        ) if comparable else None,
        "shared_stock_critical_units": stock_units["CRITICAL"],
        "shared_stock_high_units": stock_units["HIGH"],
        "critical_shortage_units": critical_shortage,
        "high_units_while_critical_short": stock_units["HIGH"] if competing else None,
    }


def citizen_sessions(total):
    credentials = [(uuid4(), uuid4().hex, uuid4().hex) for _ in range(total)]
    store = SessionStore()
    expires = timezone.now() + timedelta(hours=1)
    Session.objects.bulk_create([
        Session(session_key=key, session_data=store.encode(
            {"portal_role": "citizen", "citizen_session_id": str(citizen)},
        ), expire_date=expires)
        for citizen, key, _ in credentials
    ])
    return credentials


async def send_intake(endpoint, payload, key, csrf, *, expect_case=False, released_at=None):
    began = perf_counter() if released_at is None else released_at
    attempted_at = perf_counter()
    dispatched_at = None
    cause, data = "ok", None
    body = json.dumps(payload).encode()
    headers = (
        f"POST /api/chat/ HTTP/1.0\r\nHost: {endpoint.netloc}\r\n"
        "Accept: application/x-ndjson\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n"
        f"Cookie: sessionid={key}; csrftoken={csrf}\r\nX-CSRFToken: {csrf}\r\n"
        f"X-Request-ID: {uuid4()}\r\n\r\n"
    ).encode()
    try:
        remaining = INTAKE_TIMEOUT_SECONDS - (perf_counter() - began)
        if remaining <= 0:
            raise TimeoutError
        async with asyncio.timeout(remaining):
            reader, writer = await asyncio.open_connection(endpoint.hostname, endpoint.port)
            try:
                writer.write(headers + body)
                await writer.drain()
                dispatched_at = perf_counter()
                head = await reader.readuntil(b"\r\n\r\n")
                status = int(head.split(b" ", 2)[1])
                reply = await reader.read()
            finally:
                writer.close()
            if status != 200:
                cause = f"http_{status}"
            else:
                events = [json.loads(line) for line in reply.splitlines() if line]
                data = next((event["data"] for event in events if event["type"] == "answer"), None)
                if not isinstance(data, dict) or not data.get("conversation_id"):
                    cause = "invalid_answer"
                elif expect_case and not (data.get("incident_id") and data.get("case_reference")):
                    cause = "missing_case_reference"
    except TimeoutError:
        cause = "timeout"
    except (OSError, EOFError, ValueError, KeyError, IndexError) as exc:
        cause = type(exc).__name__
    elapsed = perf_counter() - began
    return {
        "cause": cause, "seconds": elapsed, "attempted_after_seconds": attempted_at - began,
        "dispatched_after_seconds": dispatched_at - began if dispatched_at is not None else None,
        "data": data if cause == "ok" else None,
    }


@override_settings(
    RESOURCE_V2_OPTIMIZER_ENABLED=True,
    RESOURCE_V2_WAREHOUSE_BY_RESOURCE={},
    RESOURCE_V2_CARGO_WEIGHTS=[],
    RESOURCE_V2_CARGO_VEHICLES=[],
)
class MvpKpiPilot(LiveServerTestCase):
    def setUp(self):
        self.attempts = []
        self.lock = Lock()
        self.route_available = True
        self.enterContext(patch.object(chat_api, "run_agent", side_effect=self.citizen_fixture))
        self.enterContext(patch.object(planner, "extract_assessments", return_value=[]))
        self.enterContext(patch.object(planner, "review_plan", return_value=planner.PlanReview(
            executive_summary="ผลจำลองสำหรับตรวจร่าง",
        )))
        self.start_route_fixture()
        Resource.objects.filter(resource_name=TRUCK).update(status="Archived")
        self.resource = Resource.objects.create(
            resource_id="KPI-TRUCK", resource_name=TRUCK, unit=UNIT, quantity=30, status="Available",
            province="สงขลา", amphoe="หาดใหญ่", tambon="คอหงส์", latitude=7, longitude=100.47,
            transport_mode=Resource.TransportMode.ROAD,
        )

    @staticmethod
    def citizen_fixture(*, message, **kwargs):
        critical = "ผู้ป่วยติดเตียง" in message
        return SimpleNamespace(
            reports_incident=True, priority="CRITICAL" if critical else "HIGH",
            inferred_resource=TRUCK, qty_needed=2 if critical else 1,
            vulnerable_people=["ผู้ป่วยติดเตียง"] if critical else [],
            problem=message, location="จุดทดสอบ", agent_reply="รับข้อมูลแล้วค่ะ",
            needs_incident_location="ส่งหมุดไม่ได้" in message,
            is_same_as_login_location=True,
        )

    def start_route_fixture(self):
        pilot = self

        class OsrmHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlsplit(self.path)
                if not url.path.startswith("/table/v1/driving/"):
                    self.send_error(404)
                    return
                query = parse_qs(url.query)
                sources = query["sources"][0].split(";")
                destinations = query["destinations"][0].split(";")
                duration, distance = (120, 4000) if pilot.route_available else (None, None)
                body = json.dumps({
                    "code": "Ok",
                    "durations": [[duration for _ in destinations] for _ in sources],
                    "distances": [[distance for _ in destinations] for _ in sources],
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), OsrmHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.enterContext(self.settings(RESOURCE_V2_OSRM_URL=f"http://127.0.0.1:{server.server_port}"))

    def login(self, session, role):
        url = f"{self.live_server_url}/login/{role}/"
        session.get(url, timeout=30).raise_for_status()
        reply = session.post(url, data={"code": "test", "csrfmiddlewaretoken": session.cookies["csrftoken"]},
                             timeout=30, allow_redirects=False)
        self.assertEqual(reply.status_code, 302)

    def post(self, session, kind, payload):
        is_chat = kind == "intake"
        path = "/api/chat/" if is_chat else "/api/resource-agent/v2/plan/"
        timeout = 30 if is_chat else 60
        request_id = str(uuid4())
        began = timezone.now()
        started = perf_counter()
        outcome, result, status = "ok", None, None
        try:
            response = session.post(
                self.live_server_url + path, json=payload, timeout=timeout,
                headers={"X-CSRFToken": session.cookies["csrftoken"], "X-Request-ID": request_id,
                         "Accept": "application/x-ndjson" if is_chat else "application/json"},
            )
            status = response.status_code
            response.raise_for_status()
            if is_chat:
                events = [json.loads(line) for line in response.text.splitlines() if line]
                result = next((event["data"] for event in reversed(events) if event["type"] == "answer"), None)
            else:
                result = response.json()
            if not isinstance(result, dict) or not result.get("conversation_id" if is_chat else "draft_id"):
                outcome = "failed"
        except requests.Timeout:
            outcome = "timeout"
        except (requests.RequestException, ValueError, KeyError):
            outcome = "failed"
        elapsed = perf_counter() - started
        if elapsed >= timeout:
            outcome = "timeout"
        with self.lock:
            self.attempts.append((kind, outcome, elapsed, request_id, status))
        return result if outcome == "ok" else None, began, elapsed

    def intake(self, case_number, critical, barrier=None, disconnect=None):
        expected = {"priority": "CRITICAL" if critical else "HIGH", "quantity": 2 if critical else 1}
        profile = {"before": "stop_before_confirmation", "after": "stop_after_confirmation",
                   "missing_pin": "missing_pin"}.get(disconnect, "complete")
        expected["transcript"] = []
        confirmed_at = None
        first_id = None
        with requests.Session() as citizen:
            self.login(citizen, "citizen")
            if barrier:
                barrier.wait(timeout=35)
            for stage, turn in intake_script(case_number, critical, profile):
                payload = {**turn, **({"conversation_id": expected["conversation_id"]}
                                     if "conversation_id" in expected else {})}
                if expected["transcript"]:
                    sleep(.08 + (case_number % 3) * .04)
                answered, _, _ = self.post(citizen, "intake", payload)
                expected["transcript"].append(transcript_turn(stage, payload, answered))
                if not answered:
                    break
                conversation = expected.setdefault("conversation_id", answered["conversation_id"])
                if answered.get("incident_id"):
                    expected["incident_id"] = answered["incident_id"]
                if stage == "confirmation" and disconnect == "after":
                    first_id = answered["incident_id"]
                    confirmed_at = Conversation.objects.get(pk=conversation).confirmed_at
                    self.assertIsNotNone(confirmed_at)
                if stage == "retry_confirmation":
                    self.assertEqual(answered["incident_id"], first_id)
                    self.assertEqual(Conversation.objects.get(pk=conversation).confirmed_at, confirmed_at)
        return expected

    def plan(self, staff, expected):
        ids = [case["incident_id"] for case in expected if case.get("incident_id")]
        result, clicked_at, api_wait = self.post(staff, "planning", {
            "incident_ids": ids, "scope": {"level": "amphoe", "value": DISTRICT},
        })
        self.assertIsNotNone(result, self.attempts[-1])
        saved = ResourcePlanDraft.objects.get(pk=result["draft_id"])
        self.assertEqual(saved.payload, {key: result[key] for key in saved.payload})
        self.assertEqual(result["optimization"]["status"], "OPTIMAL")
        page = staff.get(self.live_server_url + result["draft_url"], timeout=30)
        self.assertEqual(page.status_code, 200)
        return result, saved.created_at, clicked_at, api_wait

    def score(self, cases, plan, created):
        received, critical_full, critical_total = 0, 0, 0
        outcomes = Counter()
        reasons = Counter()
        latencies = {key: [] for key in ("message_to_confirm", "confirm_to_draft", "total")}
        for case in cases:
            case_id = case.get("incident_id")
            critical = case["priority"] == "CRITICAL"
            critical_total += critical
            if not case_id:
                outcomes["missing"] += 1
                continue
            conversation = case["conversation_id"]
            incident = Incident.objects.select_related("conversation").get(pk=case_id, conversation_id=conversation)
            self.assertEqual((incident.amphoe, incident.province), (DISTRICT, PROVINCE))
            self.assertEqual((incident.priority, incident.inferred_resource, incident.qty_needed),
                             (case["priority"], TRUCK, case["quantity"]))
            first = Message.objects.filter(conversation_id=conversation, role="user").earliest("created_at")
            confirmed = incident.conversation.confirmed_at
            self.assertLessEqual(first.created_at, confirmed)
            self.assertLessEqual(confirmed, created)
            latencies["message_to_confirm"].append((confirmed - first.created_at).total_seconds())
            traces = [item for item in plan["decision_traces"] if item["incident_id"] == case_id]
            sent = sum(item["quantity"] for item in plan["dispatch_steps"]
                       if item["incident_id"] == case_id and (item["resource_name"], item["unit"]) == (TRUCK, UNIT))
            unmet = [row for row in plan["unmet"] if row["incident_id"] == case_id
                     and (row["resource_name"], row["unit"]) == (TRUCK, UNIT)]
            reasons.update(row.get("reason_code", "MISSING_CODE") for row in unmet)
            demand = case["quantity"]
            complete = sent == demand and not unmet
            explained = (sent < demand and all(row.get("reason_code") for row in unmet)
                         and sum(row["shortage"] for row in unmet) == demand - sent)
            if len(traces) != 1 or not (complete or explained):
                outcomes["missing"] += 1
                continue
            received += 1
            latencies["confirm_to_draft"].append((created - confirmed).total_seconds())
            latencies["total"].append((created - first.created_at).total_seconds())
            critical_full += critical and complete
            outcomes["full" if complete else "partial" if sent else "none_with_reason"] += 1
        return {
            "forwarded": [received, len(cases)], "critical_full": [critical_full, critical_total],
            "outcomes": dict(outcomes), "reasons": dict(reasons),
            "seconds": {key: percentiles(samples) for key, samples in latencies.items()},
        }

    def test_intake_and_planning_smoke(self):
        before = self.intake(1, False, disconnect="before")
        self.assertIsNone(Conversation.objects.get(pk=before["conversation_id"]).confirmed_at)
        self.assertFalse(Incident.objects.filter(conversation_id=before["conversation_id"]).exists())
        retried = self.intake(2, True, disconnect="after")
        self.assertEqual(Incident.objects.filter(conversation_id=retried["conversation_id"]).count(), 1)
        missing = self.intake(3, False, disconnect="missing_pin")
        self.assertIsNone(Conversation.objects.get(pk=missing["conversation_id"]).confirmed_at)
        self.assertFalse(Incident.objects.filter(conversation_id=missing["conversation_id"]).exists())
        self.assertEqual(missing["transcript"][-1]["action"], "choose_location")

        report = {"load": {}}
        with requests.Session() as staff:
            self.login(staff, "staff")
            Resource.objects.filter(pk=self.resource.pk).update(quantity=100)
            self.route_available = True
            for count in (1, 5, 10, 25):
                start = len(self.attempts)
                barrier = Barrier(count)
                with ThreadPoolExecutor(max_workers=count) as pool:
                    futures = [pool.submit(self.intake, count * 100 + i, i % 4 == 0, barrier)
                               for i in range(count)]
                    wave = [future.result() for future in futures]
                ids = [case["incident_id"] for case in wave if case.get("incident_id")]
                self.assertEqual(len(ids), len(set(ids)))
                plan_result, created, _, _ = self.plan(staff, wave)
                summary = self.score(wave, plan_result, created)
                for kind in ("intake", "planning"):
                    calls = [row for row in self.attempts[start:] if row[0] == kind]
                    summary[kind] = dict(
                        total=len(calls), failures=sum(row[1] == "failed" for row in calls),
                        timeouts=sum(row[1] == "timeout" for row in calls),
                        seconds=percentiles([row[2] for row in calls if row[1] == "ok"]),
                    )
                report["load"][count] = summary

        print("MVP_KPI_SMOKE " + json.dumps(report, ensure_ascii=False, sort_keys=True))
        for count, summary in report["load"].items():
            self.assertEqual(summary["forwarded"], [count, count])
            self.assertEqual(summary["intake"]["total"], count * 7)
            self.assertEqual(summary["planning"]["total"], 1)
            for kind in ("intake", "planning"):
                self.assertEqual(summary[kind]["failures"] + summary[kind]["timeouts"], 0)

    def test_confirmation_is_recorded_even_when_incident_processing_fails(self):
        with requests.Session() as citizen:
            self.login(citizen, "citizen")
            first, _, _ = self.post(citizen, "intake", {"message": "น้ำท่วม ยังไม่มีผู้เปราะบาง"})
            conversation = Conversation.objects.get(pk=first["conversation_id"])
            payload = {"conversation_id": str(conversation.pk), "message": "ยืนยันขอรถยกสูง",
                       "latitude": 7.0, "longitude": 100.46, "confirmed_voice_incident": True}
            with patch.object(chat_api, "run_agent", side_effect=RuntimeError("fixture unavailable")):
                failed, _, _ = self.post(citizen, "intake", payload)
            self.assertIsNone(failed)
            conversation.refresh_from_db()
            confirmed_at = conversation.confirmed_at
            self.assertIsNotNone(confirmed_at)
            self.assertFalse(Incident.objects.filter(conversation=conversation).exists())
            retried, _, _ = self.post(citizen, "intake", payload)
            self.assertIsNotNone(retried["incident_id"])
            conversation.refresh_from_db()
            self.assertEqual(conversation.confirmed_at, confirmed_at)

    @skipUnless(os.getenv("MVP_KPI_LOAD_1000") == "1", "opt-in 1,000-session load test")
    def test_one_thousand_citizen_sessions(self):
        total = 1000
        concurrency = int(os.getenv("MVP_KPI_LOAD_CONCURRENCY", str(total)))
        mixed = os.getenv("MVP_KPI_LOAD_MIXED") == "1"
        human_pace = os.getenv("MVP_KPI_HUMAN_PACE") == "1"
        self.assertLessEqual(1, concurrency)
        self.assertLessEqual(concurrency, total)
        credentials = citizen_sessions(total)
        attempts = {stage: [] for stage, _ in intake_script(
            0, False, "stop_after_confirmation", human_pace=human_pace,
        )}
        profiles = (
            ("complete", "complete", "complete", "complete", "missing_pin",
             "complete", "stop_before_confirmation", "complete", "missing_pin", "stop_after_confirmation",
             "complete", "complete", "stop_before_confirmation", "complete", "missing_pin",
             "complete", "complete", "stop_before_confirmation", "complete", "stop_after_confirmation")
            if mixed else ("complete",)
        )
        scenario_members = {profile: [] for profile in dict.fromkeys(profiles)}
        expected_areas = Counter()
        for index, (citizen, _, _) in enumerate(credentials):
            scenario_members[profiles[index % len(profiles)]].append(citizen)
            area = incident_area(*hat_yai_point(index))
            self.assertEqual((area["amphoe"], area["province"]), (DISTRICT, PROVINCE), index)
            expected_areas[area["tambon"]] += 1
        # Select before intake to keep failed or missing cases in the KPI denominator.
        eligible = [index for index in range(total)
                    if profiles[index % len(profiles)] in ("complete", "stop_after_confirmation")]
        sample = []
        for critical, quota in ((True, 20), (False, 80)):
            pool = [index for index in eligible if (index % 5 == 0) == critical]
            self.assertGreaterEqual(len(pool), quota)
            sample.extend({
                "index": pool[(position * len(pool)) // quota],
                "priority": "CRITICAL" if critical else "HIGH",
                "quantity": 2 if critical else 1,
            } for position in range(quota))
        sample.sort(key=lambda row: row["index"])
        retry_matches = []
        missing_pin_prompts = []
        sample_indices = {profile: profiles.index(profile) for profile in set(profiles)}
        transcripts = {profile: [] for profile in sample_indices}
        completed_turns = Counter()
        session_seconds = defaultdict(list)
        endpoint = urlsplit(self.live_server_url)
        server_errors = Counter()

        class CountServerErrors(logging.Handler):
            def emit(self, record):
                if record.exc_info and getattr(record, "status_code", None) == 500:
                    exception = record.exc_info[1]
                    sqlstate = getattr(exception.__cause__, "sqlstate", None)
                    label = type(exception).__name__
                    if sqlstate:
                        label += f":{sqlstate}"
                    server_errors[label] += 1

        logger = logging.getLogger("django.request")
        handler = CountServerErrors()
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)

        async def load():
            semaphore = asyncio.Semaphore(total if human_pace else concurrency)
            request_slots = asyncio.Semaphore(concurrency)

            async def send(stage, payload, key, csrf):
                result = await send_intake(
                    endpoint, payload, key, csrf,
                    expect_case=stage in ("confirmation", "retry_confirmation"),
                )
                attempts[stage].append((result["cause"], result["seconds"]))
                return result["data"]

            async def report(index, key, csrf):
                async with semaphore:
                    profile = profiles[index % len(profiles)]
                    if human_pace:
                        await asyncio.sleep(index % 41 * .5)
                    began = perf_counter()
                    pace_factor = .90 + (index % 21) * .01
                    conversation_id = None
                    initial_incident_id = None
                    count = 0
                    for stage, turn in intake_script(index, index % 5 == 0, profile, human_pace=human_pace):
                        if human_pace:
                            offsets = (*REFERENCE_USER_OFFSETS, REFERENCE_USER_OFFSETS[-1] + 20.077)
                            await asyncio.sleep(max(0, began + offsets[count] * pace_factor - perf_counter()))
                        elif count:
                            await asyncio.sleep(.08 + (index % 3) * .04)
                        payload = {**turn, **({"conversation_id": conversation_id} if conversation_id else {})}
                        async with request_slots:
                            sent_after = perf_counter() - began
                            answered = await send(stage, payload, key, csrf)
                        count += 1
                        if sample_indices[profile] == index:
                            transcripts[profile].append({
                                **transcript_turn(stage, payload, answered),
                                "sent_after_first_seconds": round(sent_after, 3),
                            })
                        if not answered:
                            if stage == "retry_confirmation":
                                retry_matches.append(False)
                            break
                        conversation_id = answered["conversation_id"]
                        if stage == ("landmark_check" if human_pace else "landmark") and profile == "missing_pin":
                            missing_pin_prompts.append(answered.get("action") == "choose_location")
                        if stage == "confirmation":
                            initial_incident_id = answered["incident_id"]
                        if stage == "retry_confirmation":
                            retry_matches.append(answered["incident_id"] == initial_incident_id)
                    completed_turns[count] += 1
                    session_seconds[profile].append(perf_counter() - began)

            await asyncio.gather(*(report(index, key, csrf)
                                   for index, (_, key, csrf) in enumerate(credentials)))

        started = perf_counter()
        asyncio.run(load())
        elapsed = perf_counter() - started
        conversations = Conversation.objects.filter(citizen_session_id__in=[row[0] for row in credentials])
        incidents = Incident.objects.filter(conversation__in=conversations)
        self.assertFalse(incidents.exclude(amphoe=DISTRICT, province=PROVINCE).exists())
        self.assertEqual(sum(expected_areas.values()), total)
        intake_rows = sum(attempts.values(), [])
        summary = {
            "target_sessions": total, "max_active_sessions": concurrency, "elapsed_seconds": round(elapsed, 3),
            "conversations_saved": conversations.count(),
            "confirmations_saved": conversations.filter(confirmed_at__isnull=False).count(),
            "incidents_saved": incidents.count(),
            "area": {"amphoe": DISTRICT, "province": PROVINCE, "planned_coordinates_checked": total,
                     "planned_tambon_counts": dict(expected_areas),
                     "recorded_incidents_tambon_counts": dict(Counter(incidents.values_list("tambon", flat=True)))},
            "distinct_confirmed_sessions": conversations.filter(confirmed_at__isnull=False)
            .values("citizen_session_id").distinct().count(),
            "server_exceptions": dict(server_errors),
            "transcripts": transcripts,
            "user_message_counts": dict(completed_turns),
            "pacing": ({
                "mode": "reference_wall_clock", "reference_user_offsets_seconds": REFERENCE_USER_OFFSETS,
                "pace_factor_range": [.9, 1.1], "arrival_spread_seconds": 20,
                "max_in_flight_http_requests": concurrency,
                "conversation_seconds_by_profile": {
                    profile: percentiles(values) for profile, values in session_seconds.items()
                },
            } if human_pace else {"mode": "compressed"}),
            "requests": {},
        }
        if mixed:
            summary["scenarios"] = {}
            for profile, members in scenario_members.items():
                group = conversations.filter(citizen_session_id__in=members)
                summary["scenarios"][profile] = {
                    "target": len(members), "conversations_saved": group.count(),
                    "confirmations_saved": group.filter(confirmed_at__isnull=False).count(),
                    "incidents_saved": Incident.objects.filter(conversation__in=group).count(),
                }
            summary["missing_pin_prompts"] = sum(missing_pin_prompts)
            summary["retry_same_incident"] = sum(retry_matches)
        for stage, rows in {**attempts, "all_intake": intake_rows}.items():
            counts = Counter(cause for cause, _ in rows)
            summary["requests"][stage] = {
                "total": len(rows), "outcomes": dict(counts),
                "seconds_for_success": percentiles([seconds for cause, seconds in rows if cause == "ok"]),
            }
        print("MVP_KPI_LOAD_1000 " + json.dumps(summary, ensure_ascii=False, sort_keys=True))
        self.assertEqual(len(attempts["first_message"]), total)
        self.assertEqual(summary["distinct_confirmed_sessions"], summary["confirmations_saved"])
        if mixed:
            for profile in ("missing_pin", "stop_before_confirmation"):
                self.assertEqual(summary["scenarios"][profile]["confirmations_saved"], 0)
                self.assertEqual(summary["scenarios"][profile]["incidents_saved"], 0)
            self.assertEqual(summary["retry_same_incident"], len(attempts["retry_confirmation"]))

        case_ids_by_session = {
            session: {"conversation_id": conversation_id, "incident_id": incident_id}
            for session, conversation_id, incident_id in incidents.values_list(
                "conversation__citizen_session_id", "conversation_id", "pk",
            )
        }
        cases = [{**row, **case_ids_by_session.get(credentials[row["index"]][0], {})} for row in sample]
        report = {"sample_size": len(cases), "critical": 20, "high": 80,
                  "source_sessions": total, "area": summary["area"], "scenarios": {}}
        with requests.Session() as staff:
            self.login(staff, "staff")
            for label, stock, has_route in (("sufficient", 120, True), ("scarce", 21, True),
                                            ("mixed_priority", 45, True), ("no_route", 120, False)):
                Resource.objects.filter(pk=self.resource.pk).update(quantity=stock)
                self.route_available = has_route
                result, created, clicked, wait = self.plan(staff, cases)
                score = self.score(cases, result, created)
                score.update(draft_id=result["draft_id"], stock=stock,
                             planning_api_seconds=round(wait, 4),
                             planning_to_save_seconds=round((created - clicked).total_seconds(), 4))
                score["priority_order"] = priority_order_metrics(
                    cases, result, self.resource.resource_id, route_available=has_route,
                )
                self.assertLessEqual(result["total_allocated"], stock)
                report["scenarios"][label] = score

        print("MVP_KPI_RESULTS " + json.dumps(report, ensure_ascii=False, sort_keys=True))
        for scenario in report["scenarios"].values():
            self.assertEqual(scenario["forwarded"], [100, 100])
        self.assertEqual(report["scenarios"]["sufficient"]["critical_full"], [20, 20])
        self.assertEqual(report["scenarios"]["scarce"]["critical_full"], [10, 20])
        self.assertEqual(report["scenarios"]["no_route"]["critical_full"], [0, 20])
        mixed_priority = report["scenarios"]["mixed_priority"]
        self.assertEqual(mixed_priority["critical_full"], [20, 20])
        for scene in ("sufficient", "mixed_priority"):
            order = report["scenarios"][scene]["priority_order"]
            self.assertEqual(order["critical_before_first_high"], 20)
            self.assertEqual(order["first_high_case_rank"], 21)
            self.assertEqual(order["high_before_critical_pairs"], 0)
        self.assertEqual(mixed_priority["priority_order"]["high_dispatched"], 5)
        scarce = report["scenarios"]["scarce"]["priority_order"]
        self.assertEqual(scarce["shared_stock_critical_units"], 21)
        self.assertEqual(scarce["high_units_while_critical_short"], 0)
        self.assertIsNone(scarce["critical_before_first_high"])
        no_route = report["scenarios"]["no_route"]["priority_order"]
        self.assertIsNone(no_route["critical_before_first_high"])
        self.assertIsNone(no_route["high_units_while_critical_short"])

    @skipUnless(os.getenv("MVP_KPI_CONFIRM_BURST") == "1", "opt-in simultaneous confirmation burst")
    def test_one_thousand_confirmation_requests_released_together(self):
        total = 1000
        credentials = citizen_sessions(total)
        conversations = Conversation.objects.bulk_create([
            Conversation(channel=Conversation.Channel.WEB, citizen_session_id=citizen)
            for citizen, _, _ in credentials
        ])
        scenarios = [intake_script(index, index % 5 == 0, human_pace=True) for index in range(total)]
        Message.objects.bulk_create([
            Message(conversation=conversation, role="user", content=turn["message"])
            for conversation, script in zip(conversations, scenarios) for _, turn in script[:-1]
        ])
        endpoint = urlsplit(self.live_server_url)
        payloads = [{**script[-1][1], "conversation_id": str(conversation.pk)}
                    for conversation, script in zip(conversations, scenarios)]
        for payload in payloads:
            area = incident_area(payload["latitude"], payload["longitude"])
            self.assertEqual((area["amphoe"], area["province"]), (DISTRICT, PROVINCE))

        async def burst():
            ready = asyncio.Event()
            release = asyncio.Event()
            ready_count = 0
            released_at = None

            async def client(payload, key, csrf):
                nonlocal ready_count
                ready_count += 1
                if ready_count == total:
                    ready.set()
                await release.wait()
                return await send_intake(endpoint, payload, key, csrf, expect_case=True, released_at=released_at)

            tasks = [asyncio.create_task(client(payload, key, csrf))
                     for payload, (_, key, csrf) in zip(payloads, credentials)]
            await ready.wait()
            released_at = perf_counter()
            release.set()
            rows = await asyncio.gather(*tasks)
            return rows, perf_counter() - released_at, ready_count

        rows, elapsed, ready_count = asyncio.run(burst())
        outcomes = Counter(row["cause"] for row in rows)
        conversations = Conversation.objects.filter(pk__in=[row.pk for row in conversations])
        incidents = Incident.objects.filter(conversation__in=conversations)
        case_ids = {str(case_id): incident_id for case_id, incident_id in incidents.values_list(
            "conversation_id", "pk",
        )}
        self.assertFalse(incidents.exclude(amphoe=DISTRICT, province=PROVINCE).exists())
        time_to_start = [row["attempted_after_seconds"] for row in rows]
        time_to_write = [row["dispatched_after_seconds"] for row in rows
                         if row["dispatched_after_seconds"] is not None]
        report = {
            "requests_at_barrier": ready_count, "requests_total": len(rows),
            "client_in_flight_limit": None, "timeout_seconds_from_release": INTAKE_TIMEOUT_SECONDS,
            "elapsed_seconds": round(elapsed, 4), "outcomes": dict(outcomes),
            "confirmations_saved": conversations.filter(confirmed_at__isnull=False).count(),
            "incidents_saved": len(case_ids),
            "case_receipts_verified": sum(
                row["data"]["incident_id"] == case_ids.get(payload["conversation_id"])
                and row["data"]["conversation_id"] == payload["conversation_id"]
                for row, payload in zip(rows, payloads) if row["cause"] == "ok"
            ),
            "attempt_start_seconds_from_release": {**percentiles(time_to_start), "max": round(max(time_to_start), 4)},
            "socket_write_seconds_from_release": percentiles(time_to_write),
            "seconds_for_success_from_release": percentiles([row["seconds"] for row in rows if row["cause"] == "ok"]),
            "area": {"amphoe": DISTRICT, "province": PROVINCE, "planned_coordinates_checked": total},
        }
        print("MVP_KPI_CONFIRM_BURST " + json.dumps(report, ensure_ascii=False, sort_keys=True))
        self.assertEqual(ready_count, total)
        self.assertEqual(len(rows), total)
        self.assertEqual(report["case_receipts_verified"], outcomes["ok"])
