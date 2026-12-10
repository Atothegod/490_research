import uuid
from importlib import import_module
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from .models import Conversation, Incident, Message, OperationsAssignment

inbox = import_module("incidents.01-citizen_agent.inbox")
api = import_module("incidents.01-citizen_agent.api")
line = import_module("incidents.01-citizen_agent.line")


class StaffInboxTests(TestCase):
    def setUp(self):
        self.operator = get_user_model().objects.create_user("operator")
        OperationsAssignment.objects.create(user=self.operator, level=OperationsAssignment.Level.PROVINCE)
        self.client.force_login(self.operator)

    def action(self, thread, action, message=""):
        return self.client.post(reverse("staff_inbox_action", args=[thread.pk]),
                                {"action": action, "message": message})

    def test_web_handoff_pauses_agent_and_replies_only_to_owner(self):
        web = Client()
        web.post(reverse("citizen_login"), {"code": "demo"})
        thread = Conversation.objects.create(
            channel=Conversation.Channel.WEB, citizen_session_id=web.session["citizen_session_id"],
        )
        self.assertEqual(self.client.get(reverse("staff_inbox")).status_code, 200)
        self.assertEqual(self.action(thread, "take").status_code, 200)
        with patch.object(api, "run_agent") as agent:
            response = web.post(reverse("chat_api"), {"conversation_id": str(thread.pk), "message": "ขอความช่วยเหลือ"},
                                content_type="application/json")
        self.assertTrue(response.json()["human_handled"])
        agent.assert_not_called()
        self.assertEqual(self.action(thread, "reply", "เจ้าหน้าที่กำลังตรวจข้อมูลค่ะ").status_code, 200)
        url = reverse("citizen_inbox_updates", args=[thread.pk])
        self.assertEqual(web.get(url).json()["messages"][0]["role"], "staff")
        outsider = Client()
        outsider.post(reverse("citizen_login"), {"code": "demo"})
        self.assertEqual(outsider.get(url).status_code, 404)
        self.assertEqual(self.action(thread, "release").status_code, 200)
        self.assertFalse(web.get(url).json()["handled"])

    def test_line_handoff_keeps_messages_and_delivers_staff_reply(self):
        thread = Conversation.objects.create(channel=Conversation.Channel.LINE, line_user_id="example")
        line.LineSession.objects.create(external_id="user:example", conversation=thread)
        Message.objects.create(conversation=thread, role="assistant", content="สวัสดีค่ะ")
        self.assertEqual(self.action(thread, "take").status_code, 200)
        with patch.object(line, "run_agent") as agent:
            response = line._report("example", "test-event", {"type": "text"}, "น้ำท่วม")
        self.assertIsNone(response)
        agent.assert_not_called()
        with patch.object(inbox, "_push_line") as push:
            self.assertEqual(self.action(thread, "reply", "รับช่วงแล้วค่ะ").status_code, 200)
        push.assert_called_once_with(thread, "รับช่วงแล้วค่ะ")
        self.assertEqual(list(thread.messages.values_list("role", flat=True)), ["assistant", "user", "staff"])

    def test_inbox_uses_operations_area_and_django_login(self):
        outside = Conversation.objects.create(channel=Conversation.Channel.WEB, citizen_session_id=uuid.uuid4())
        Incident.objects.create(conversation=outside, province="สงขลา", amphoe="สะเดา", problem="น้ำท่วม")
        assignment = self.operator.operationsassignment
        assignment.level, assignment.amphoe = OperationsAssignment.Level.DISTRICT, "หาดใหญ่"
        assignment.save()
        self.assertEqual(self.client.get(reverse("staff_inbox_thread", args=[outside.pk])).status_code, 404)
        portal = Client()
        portal.post(reverse("staff_login"), {"code": "demo"})
        self.assertEqual(portal.get(reverse("staff_inbox_threads")).status_code, 302)


    def test_superuser_can_see_line_chat_outside_operations_province(self):
        thread = Conversation.objects.create(channel=Conversation.Channel.LINE, line_user_id="outside")
        Incident.objects.create(conversation=thread, province="ปทุมธานี", problem="น้ำท่วม")
        Message.objects.create(conversation=thread, role="user", content="ขอความช่วยเหลือ")
        url = reverse("staff_inbox_threads") + "?channel=LINE"
        self.assertEqual(self.client.get(url).json()["threads"], [])
        self.operator.is_superuser = True
        self.operator.save(update_fields=["is_superuser"])
        self.assertIn(str(thread.pk), [row["id"] for row in self.client.get(url).json()["threads"]])
        detail = self.client.get(reverse("staff_inbox_thread", args=[thread.pk])).json()
        self.assertEqual(detail["messages"][0]["content"], "ขอความช่วยเหลือ")
