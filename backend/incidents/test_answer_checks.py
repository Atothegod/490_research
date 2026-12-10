import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

checks = import_module("incidents.01-citizen_agent.answer_checks")
agent = import_module("incidents.01-citizen_agent.agent")
api = import_module("incidents.01-citizen_agent.api")


class AnswerCheckTests(SimpleTestCase):
    def test_formats_returned_tool_evidence(self):
        self.assertEqual(set(checks.CHECK_LABELS), {
            "nearby_shelters", "shelter_access_updates", "nearby_water_levels",
        })

    def test_tool_selection_comes_from_model_and_unknown_tools_are_rejected(self):
        with patch.object(agent.dspy, "LM"), patch.object(
            agent.dspy, "Predict", return_value=lambda **kwargs: SimpleNamespace(
                selected_tools=["nearby_water_levels", "not_a_tool", "nearby_water_levels"]
            ),
        ):
            with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}):
                selected = agent.plan_location_tools(history="ผู้ใช้ถามเรื่องระดับน้ำ", message="ช่วยดูให้หน่อย")
        self.assertEqual(selected, ["nearby_water_levels"])

    def test_summary_uses_evidence_and_reports_when_access_is_unknown(self):
        step = checks.summarize_check("nearby_water_levels", {"readings": [{
            "station": "คลองอู่ตะเภา", "level_msl_m": 2.3,
            "measured_at": "2026-12-09T15:30:00+07:00", "recent": False,
        }]})
        self.assertIn("2.3 ม.รทก.", step["detail"])
        self.assertIn("15:30", step["detail"])
        self.assertIn("เกิน 2 ชั่วโมง", step["detail"])
        step = checks.summarize_check("shelter_access_updates", {"updates": []})
        self.assertIn("ยังยืนยันเส้นทางเดินทางไม่ได้", step["detail"])


class AnswerCheckResponseTests(TestCase):
    def test_only_returns_checks_when_pin_matches(self):
        self.client.post(reverse("citizen_login"), {"code": "demo"})
        details = [{"label": "ตรวจสถานะศูนย์พักพิง", "detail": "ยังไม่พบศูนย์ที่ยืนยันว่าเปิดรับ"}]

        for matches_pin in (True, False):
            def respond(*, answer_checks, **kwargs):
                answer_checks.extend(details)
                return SimpleNamespace(
                    agent_reply="กรุณาตรวจสถานะกับเจ้าหน้าที่ค่ะ", reports_incident=False,
                    is_same_as_login_location=matches_pin,
                )

            with self.subTest(matches_pin=matches_pin), \
                 patch.object(api, "plan_location_tools", return_value=["nearby_shelters"]), \
                 patch.object(api, "run_agent", side_effect=respond):
                response = self.client.post(reverse("chat_api"), {
                    "message": "ศูนย์พักพิงไหนเปิดรับ", "latitude": 7, "longitude": 100,
                }, content_type="application/json")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["answer_checks"], details if matches_pin else [])


    def test_stream_sends_check_before_lookup_and_answer(self):
        self.client.post(reverse("citizen_login"), {"code": "demo"})
        with patch.object(agent.LocalRecommendations, "nearby_shelters",
                          return_value={"shelters": []}) as lookup, \
             patch.object(agent.LocalRecommendations, "shelter_access_updates", return_value={"updates": []}), \
             patch.object(agent.LocalRecommendations, "nearby_water_levels", return_value={"status": "no_nearby_data"}), \
             patch.object(api, "plan_location_tools", return_value=[
                 "nearby_shelters", "shelter_access_updates", "nearby_water_levels",
             ]), \
             patch.object(api, "run_agent", return_value=SimpleNamespace(
                 agent_reply="ตรวจสอบกับเจ้าหน้าที่ก่อนเดินทางค่ะ", reports_incident=False,
                 is_same_as_login_location=True,
             )) as predict:
            response = self.client.post(reverse("chat_api"), {
                "message": "ช่วยตรวจข้อมูลนี้", "latitude": 7, "longitude": 100,
            }, content_type="application/json", HTTP_ACCEPT="application/x-ndjson")
            self.assertTrue(response.streaming)
            stream = iter(response.streaming_content)
            self.assertEqual(json.loads(next(stream))["type"], "composing")
            self.assertEqual(json.loads(next(stream))["type"], "check_started")
            lookup.assert_not_called()
            self.assertEqual(json.loads(next(stream))["type"], "check_finished")
            lookup.assert_called_once()
            predict.assert_not_called()
            remaining = [json.loads(chunk) for chunk in stream]
            self.assertEqual([event["type"] for event in remaining], [
                "check_started", "check_finished", "check_started", "check_finished",
                "composing", "answer",
            ])
            self.assertIn("nearby_shelters", predict.call_args.kwargs["evidence"])
            self.assertEqual(remaining[-1]["data"]["reply"], "ตรวจสอบกับเจ้าหน้าที่ก่อนเดินทางค่ะ")
