from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase

from .models import Conversation, Incident, Resource

line = import_module("incidents.01-citizen_agent.line")


class LineIntakeTests(TestCase):
    def send(self, message, user_id="reporter", event_id=None):
        event = {
            "type": "message", "source": {"type": "user", "userId": user_id},
            "message": {"type": "text", "text": message} if isinstance(message, str) else message,
            "webhookEventId": event_id, "replyToken": "test",
        }
        with patch.object(line, "_reply") as reply:
            line._handle_event(event, "test")
        return reply.call_args.args[1] if reply.called else None

    def test_resume_new_case_and_edit(self):
        location = {"type": "location", "latitude": 7, "longitude": 100}
        result = SimpleNamespace(
            agent_reply="มีคนติดอยู่หรือไม่คะ", location="", problem="น้ำท่วม",
            vulnerable_people=[], priority="HIGH", is_same_as_login_location=True,
        )
        with patch.object(line, "run_agent", return_value=result) as agent:
            self.send("แจ้งเหตุน้ำท่วม")
            self.send("น้ำท่วมหน้าบ้าน")
            self.send("แจ้งเหตุน้ำท่วม")
            agent.assert_not_called()
            acknowledgement = self.send(location)
            self.assertEqual(agent.call_args.kwargs["message"], "น้ำท่วมหน้าบ้าน")
            first = Incident.objects.get(conversation__line_user_id="reporter")
            self.assertIn(first.external_incident_id, acknowledgement["text"])
            self.assertIn(first.external_incident_id, self.send("แจ้งเหตุน้ำท่วม")["text"])
            self.send("แจ้งเคสใหม่", event_id="new-1")
            self.assertIsNone(self.send("แจ้งเคสใหม่", event_id="new-1"))
            self.send(location)
            self.send("อีกบ้านหนึ่งน้ำท่วม")
            self.assertEqual(Incident.objects.filter(conversation__line_user_id="reporter").count(), 2)
            self.send(f"แก้ไขเคส {first.pk}")
            self.send({**location, "latitude": 8})
            first.refresh_from_db()
            self.assertEqual(first.latitude, 8)

    def test_report_menu_asks_for_details_before_opening_location_picker(self):
        for command in ("แจ้งเหตุน้ำท่วม", "แจ้งเคสใหม่"):
            with self.subTest(command=command):
                start = self.send(command)
                self.assertIn("เกิดอะไรขึ้น", start["text"])
                self.assertNotIn("quickReply", start)
                picker = self.send("ถนนหน้าตลาดน้ำท่วม ต้องการเรือ")
                self.assertIn("เด็กเล็ก", picker["text"])
                self.assertNotIn("quickReply", picker)

    def test_location_is_requested_after_event_and_vulnerability_answer(self):
        self.send("แจ้งเคสใหม่", user_id="ordered-flow")
        first = self.send("สะพานขาด รถเข้าไม่ได้ ต้องการอาหาร", user_id="ordered-flow")
        self.assertIn("เด็กเล็ก", first["text"])
        self.assertNotIn("quickReply", first)
        second = self.send("ไม่มีผู้สูงอายุ เด็ก หรือผู้บาดเจ็บ", user_id="ordered-flow")
        self.assertEqual(second["quickReply"]["items"][0]["action"],
                         {"type": "location", "label": "เลือกจุดเกิดเหตุ"})

    def test_pin_sent_before_report_is_retained_but_agent_waits_for_event(self):
        location = {"type": "location", "latitude": 7, "longitude": 100}
        with patch.object(line, "run_agent") as agent:
            reply = self.send(location, user_id="pin-first")
        self.assertIn("เล่าก่อน", reply["text"])
        agent.assert_not_called()
        self.assertFalse(Incident.objects.filter(conversation__line_user_id="pin-first").exists())

    def test_retains_landmark_separately_from_pin_in_both_message_orders(self):
        pin = {"type": "location", "latitude": 7, "longitude": 100, "title": "ป้ายจากแผนที่"}
        result = SimpleNamespace(
            agent_reply="รับทราบค่ะ", location="ซอย 5 ข้างโรงเรียน", problem="น้ำท่วม",
            vulnerable_people=[], priority="HIGH", is_same_as_login_location=True,
        )
        cases = Incident.objects.filter(conversation__line_user_id__in=("text-first", "pin-first"))
        with patch.object(line, "run_agent", return_value=result):
            pending = self.send("น้ำท่วมซอย 5 ข้างโรงเรียน", user_id="text-first")
            self.assertEqual(pending["quickReply"]["items"][0]["action"]["type"], "location")
            self.assertFalse(cases.exists())
            self.send(pin, user_id="text-first")
            self.assertIn("จุดสังเกต", self.send(pin, user_id="pin-first")["text"])
            self.send("น้ำท่วมซอย 5 ข้างโรงเรียน", user_id="pin-first")
            self.assertEqual(cases.count(), 2)
            for case in cases:
                self.assertEqual((case.latitude, case.longitude, case.location),
                                 (7, 100, "ซอย 5 ข้างโรงเรียน"))
            result.location = None
            self.send("เพิ่มข้อมูลผู้ประสบภัย", user_id="pin-first")
            self.send({**pin, "latitude": 8}, user_id="pin-first")
            case = Incident.objects.get(conversation__line_user_id="pin-first")
            self.assertEqual((case.latitude, case.location), (8, "ซอย 5 ข้างโรงเรียน"))

    def test_start_reuses_pin_sent_before_report_menu(self):
        result = SimpleNamespace(
            agent_reply="รับทราบค่ะ", location="หน้าตลาด", problem="น้ำท่วม",
            vulnerable_people=[], priority="HIGH", is_same_as_login_location=True,
        )
        with patch.object(line, "run_agent", return_value=result) as agent:
            self.send({"type": "location", "latitude": 7, "longitude": 100})
            menu = self.send("แจ้งเคสใหม่")
            self.assertIn("รับหมุดแล้ว", menu["text"])
            self.assertNotIn("quickReply", menu)
            self.send("น้ำท่วมหน้าตลาด")
        self.assertEqual(agent.call_args.kwargs["lat"], 7)
        self.assertEqual(Incident.objects.get(conversation__line_user_id="reporter").location, "หน้าตลาด")

    def test_waits_for_correct_incident_pin_when_report_points_elsewhere(self):
        pin = {"type": "location", "latitude": 7, "longitude": 100}
        result = SimpleNamespace(
            agent_reply="หมุดไม่ตรงค่ะ", location="หน้าโรงเรียน", problem="น้ำท่วม",
            vulnerable_people=[], priority="HIGH", is_same_as_login_location=False,
        )
        with patch.object(line, "run_agent", return_value=result):
            self.send(pin)
            prompt = self.send("เหตุอยู่คนละจุด หน้ารั้วโรงเรียน")
            self.assertEqual(prompt["quickReply"]["items"][0]["action"]["type"], "location")
            self.assertFalse(Incident.objects.filter(conversation__line_user_id="reporter").exists())
            result.is_same_as_login_location = True
            self.send({**pin, "latitude": 8})
        case = Incident.objects.get(conversation__line_user_id="reporter")
        self.assertEqual((case.latitude, case.location), (8, "หน้าโรงเรียน"))

    def test_status_uses_public_note_and_checks_owner(self):
        conversation = Conversation.objects.create(channel="LINE", line_user_id="reporter")
        case = Incident.objects.create(
            conversation=conversation, latitude=7, longitude=100, problem="น้ำท่วม",
            status=Incident.Status.REVIEWING, public_status_note="กำลังตรวจพิกัด",
        )
        with patch.object(line, "summarize_status", return_value="เจ้าหน้าที่กำลังตรวจพิกัด") as summarize:
            latest = self.send("ติดตามสถานะ")
            case.refresh_from_db()
            self.assertIn("เจ้าหน้าที่กำลังตรวจพิกัด", latest["text"])
            self.assertIn(case.external_incident_id, latest["text"])
            self.assertIn("กำลังตรวจสอบ", self.send("สถานะเคสของฉันเป็นอย่างไร")["text"])
            self.assertIn(case.external_incident_id, self.send(f"ติดตามสถานะ {case.external_incident_id}")["text"])
            foreign_reply = self.send(f"ติดตามสถานะ {case.pk}", user_id="other")
            self.assertIn("ไม่พบเคส", foreign_reply["text"])
            self.assertEqual(summarize.call_count, 3)

    def test_call_replies_with_blue_tel_button(self):
        message = self.send("โทรขอความช่วยเหลือ")
        button = message["contents"]["footer"]["contents"][0]
        self.assertEqual(message["type"], "flex")
        self.assertEqual(button["color"], "#1677D2")
        self.assertEqual(button["action"]["uri"], "tel:0874919999")

    def test_shelter_page_limits_public_data(self):
        shelter = Resource.objects.create(
            resource_id="test-shelter", resource_name="ศูนย์พักพิงชั่วคราว",
            specification="ศูนย์ทดสอบ", latitude=7, longitude=100,
            status="Available", coordinator_contact="private-test-number",
        )
        response = self.client.get("/shelters/")
        self.assertEqual(response.status_code, 200)
        rows = response.context["shelters"]
        self.assertIn({"name": shelter.specification, "address": "", "lat": 7, "lon": 100}, rows)
        self.assertContains(response, "<strong>ศูนย์ทดสอบ</strong>", html=True)
        self.assertNotContains(response, "private-test-number")
        self.assertNotContains(response, "incident-data")
