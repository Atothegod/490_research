import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .admin_geography import incident_area
from .models import Incident


HAT_YAI = {"tambon": "หาดใหญ่", "amphoe": "หาดใหญ่", "province": "สงขลา"}
KHLONG_HAE = {**HAT_YAI, "tambon": "คลองแห"}
UNKNOWN = {"tambon": "", "amphoe": "", "province": ""}


class AdministrativeBoundaryTests(SimpleTestCase):
    def test_maps_coordinates_and_leaves_unmatched_pins_blank(self):
        self.assertEqual(incident_area(7.00633, 100.472435), HAT_YAI)
        self.assertEqual(incident_area(7.06053, 100.474165), KHLONG_HAE)
        self.assertEqual(incident_area(13.7515, 100.492), {
            "tambon": "พระบรมมหาราชวัง", "amphoe": "เขตพระนคร", "province": "กรุงเทพมหานคร",
        })
        self.assertEqual(incident_area(2, 100), UNKNOWN)
        self.assertEqual(incident_area(7.00633, 100.472435, matches_pin=False), UNKNOWN)


class IncidentAreaTests(TestCase):
    result = SimpleNamespace(
        reports_incident=True, agent_reply="รับแจ้งแล้วค่ะ", location="หน้าตลาด",
        problem="น้ำท่วม", vulnerable_people=[], priority="HIGH", is_same_as_login_location=True,
    )

    def test_web_create_and_edit_update_area(self):
        api = import_module("incidents.01-citizen_agent.api")
        self.client.post(reverse("citizen_login"), {"code": "demo"})
        with patch.object(api, "run_agent", return_value=self.result):
            result = self.client.post(reverse("chat_api"), {
                "message": "น้ำท่วมหน้าตลาด", "latitude": 7.00633, "longitude": 100.472435,
            }, content_type="application/json").json()
        self.assertIn(result["case_reference"], result["reply"])
        self.assertRegex(result["case_reference"], r"^CIT-\d{8}-[A-Z2-9]{8}$")
        self.assertEqual(result["area"], HAT_YAI)
        case = Incident.objects.get(pk=result["incident_id"])
        self.assertEqual(case.tambon, "หาดใหญ่")
        with patch.object(api, "run_agent", return_value=SimpleNamespace(case_status_reference="latest")):
            status = self.client.post(reverse("chat_api"), {
                "conversation_id": result["conversation_id"], "message": "เรื่องที่แจ้งไปเป็นไงบ้าง",
            }, content_type="application/json").json()
        self.assertIn(result["case_reference"], status["reply"])
        self.assertIn(case.get_status_display(), status["reply"])
        response = self.client.post(reverse("chat_api"), {
            "conversation_id": result["conversation_id"], "message": "หน้าตลาด",
            "latitude": 7.06053, "longitude": 100.474165, "update_incident_pin": True,
        }, content_type="application/json")
        self.assertEqual(response.json()["area"], KHLONG_HAE)
        case.refresh_from_db()
        self.assertEqual(case.tambon, "คลองแห")

    def test_web_intake_asks_about_incident_before_location(self):
        api = import_module("incidents.01-citizen_agent.api")
        self.client.post(reverse("citizen_login"), {"code": "demo"})
        response = self.client.post(reverse("chat_api"), {
            "message": "สะพานขาด รถเข้าไม่ได้ ต้องการอาหาร",
        }, content_type="application/json", HTTP_ACCEPT="application/x-ndjson")
        result = SimpleNamespace(**vars(self.result))
        result.agent_reply = "มีเด็กเล็กหรือผู้ที่ต้องการความช่วยเหลืออยู่ด้วยไหมคะ?"
        with patch.object(api, "run_agent", return_value=result):
            events = [json.loads(line) for line in response.streaming_content]
        answer = events[-1]["data"]
        self.assertIn("เด็กเล็ก", answer["reply"])
        self.assertNotEqual(answer.get("action"), "choose_location")
        self.assertFalse(Incident.objects.filter(conversation_id=answer["conversation_id"]).exists())

        response = self.client.post(reverse("chat_api"), {
            "conversation_id": answer["conversation_id"],
            "message": "ไม่มีเด็ก ผู้สูงอายุ หรือผู้บาดเจ็บ",
        }, content_type="application/json", HTTP_ACCEPT="application/x-ndjson")
        result.agent_reply = "ช่วยเลือกตำแหน่งจุดเกิดเหตุค่ะ"
        result.needs_incident_location = True
        with patch.object(api, "run_agent", return_value=result):
            events = [json.loads(line) for line in response.streaming_content]
        self.assertEqual(events[-1]["data"]["action"], "choose_location")
        self.assertFalse(Incident.objects.filter(conversation_id=answer["conversation_id"]).exists())

    def test_web_general_question_without_pin_uses_agent(self):
        api = import_module("incidents.01-citizen_agent.api")
        self.client.post(reverse("citizen_login"), {"code": "demo"})
        result = SimpleNamespace(**vars(self.result))
        result.agent_reply = "นทีช่วยรับแจ้งเหตุและให้ข้อมูลในพื้นที่ได้ค่ะ"
        result.reports_incident = False
        with patch.object(api, "run_agent", return_value=result) as agent:
            answer = self.client.post(reverse("chat_api"), {
                "message": "นายช่วยอะไรได้บ้าง",
            }, content_type="application/json").json()
        agent.assert_called_once()
        self.assertEqual(answer["reply"], result.agent_reply)
        self.assertNotIn("action", answer)
        self.assertFalse(Incident.objects.filter(conversation_id=answer["conversation_id"]).exists())

    def test_line_create_and_edit_update_area(self):
        line = import_module("incidents.01-citizen_agent.line")
        with patch.object(line, "run_agent", return_value=self.result):
            line._report("area-reporter", None, {"type": "text"}, "น้ำท่วมหน้าตลาด")
            line._report("area-reporter", None, {
                "type": "location", "latitude": 7.00633, "longitude": 100.472435,
            }, "")
            case = Incident.objects.get(conversation__line_user_id="area-reporter")
            self.assertEqual(case.tambon, "หาดใหญ่")
            line._report("area-reporter", None, {
                "type": "location", "latitude": 7.06053, "longitude": 100.474165,
            }, "")
        case.refresh_from_db()
        self.assertEqual((case.tambon, case.amphoe, case.province),
                         ("คลองแห", "หาดใหญ่", "สงขลา"))
