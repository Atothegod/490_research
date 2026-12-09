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
            self.send(location)
            self.assertEqual(agent.call_args.kwargs["message"], "น้ำท่วมหน้าบ้าน")
            first = Incident.objects.get(conversation__line_user_id="reporter")
            self.assertIn(f"#{first.pk}", self.send("แจ้งเหตุน้ำท่วม")["text"])
            self.send("แจ้งเคสใหม่", event_id="new-1")
            self.assertIsNone(self.send("แจ้งเคสใหม่", event_id="new-1"))
            self.send(location)
            self.send("อีกบ้านหนึ่งน้ำท่วม")
            self.assertEqual(Incident.objects.filter(conversation__line_user_id="reporter").count(), 2)
            self.send(f"แก้ไขเคส {first.pk}")
            self.send({**location, "latitude": 8})
            first.refresh_from_db()
            self.assertEqual(first.latitude, 8)

    def test_status_uses_public_note_and_checks_owner(self):
        conversation = Conversation.objects.create(channel="LINE", line_user_id="reporter")
        case = Incident.objects.create(
            conversation=conversation, latitude=7, longitude=100, problem="น้ำท่วม",
            status=Incident.Status.REVIEWING, public_status_note="กำลังตรวจพิกัด",
        )
        with patch.object(line, "summarize_status", return_value="เจ้าหน้าที่กำลังตรวจพิกัด") as summarize:
            self.assertIn("เจ้าหน้าที่กำลังตรวจพิกัด", self.send("ติดตามสถานะ")["text"])
            foreign_reply = self.send(f"ติดตามสถานะ {case.pk}", user_id="other")
            self.assertIn("ไม่พบเคส", foreign_reply["text"])
            summarize.assert_called_once()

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
