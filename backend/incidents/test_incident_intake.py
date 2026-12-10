from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase

from .models import Conversation, Incident, Message

api = import_module("incidents.01-citizen_agent.api")


class IncidentIntakeTests(TestCase):
    def test_pin_resume_extracts_original_report_and_preserves_fields_on_followup(self):
        conversation = Conversation.objects.create(channel=Conversation.Channel.WEB)
        original = "น้ำท่วมซอย 5 มีผู้ได้รับผลกระทบ 12 คน ผู้สูงอายุ 2 คน ขอเรือ 1 ลำ"
        Message.objects.create(conversation=conversation, role="user", content=original)
        for _ in range(21):
            Message.objects.create(conversation=conversation, role="assistant", content="รับทราบค่ะ")

        result = SimpleNamespace(
            reports_incident=True, problem="น้ำท่วม", location="ซอย 5", priority="HIGH",
            is_same_as_login_location=True, vulnerable_people=["ผู้สูงอายุ 2 คน"],
            affected_people=12, vulnerable_groups={"ผู้สูงอายุ": 2},
            explicit_request="เรือ 1 ลำ", inferred_resource="เรือท้องแบน", qty_needed=1,
            access_constraints=[], agent_reply="รับทราบค่ะ",
        )
        with patch.object(api, "plan_location_tools", return_value=[]), patch.object(
            api, "run_agent", return_value=result,
        ) as extract:
            answer = next(api._chat_turn(
                conversation, "ส่งหมุดจุดเกิดเหตุแล้ว", 7, 100, "", "จุดเกิดเหตุ: 7, 100",
                {"location_source": "หมุดจุดเกิดเหตุ"}, {"shared_incident_pin": True}, False,
            ))
            self.assertIn(original, extract.call_args.kwargs["history"])
            self.assertEqual(answer["data"]["conversation_id"], str(conversation.pk))

            result.affected_people = None
            result.explicit_request = None
            result.vulnerable_groups = {}
            result.qty_needed = None
            conversation.refresh_from_db()
            next(api._chat_turn(conversation, "ขอเพิ่มจุดสังเกต", 7, 100, "", "", {}, {}, False))

        incident = Incident.objects.get(conversation=conversation)
        self.assertEqual(incident.affected_people, 12)
        self.assertEqual(incident.vulnerable_groups, {"ผู้สูงอายุ": 2})
        self.assertEqual(incident.explicit_request, "เรือ 1 ลำ")
        self.assertEqual(incident.qty_needed, 1)

    def test_new_incident_in_same_chat_does_not_overwrite_saved_case(self):
        conversation = Conversation.objects.create(channel=Conversation.Channel.WEB)
        incident = Incident.objects.create(
            conversation=conversation, problem="คนติดลิฟต์", latitude=7, longitude=100,
            explicit_request="ขอความช่วยเหลือด่วน",
        )
        result = SimpleNamespace(
            reports_incident=True, starts_new_incident=True, problem="น้ำท่วม",
            is_same_as_login_location=True, agent_reply="รับทราบค่ะ",
        )
        with patch.object(api, "plan_location_tools", return_value=[]), patch.object(
            api, "run_agent", return_value=result,
        ):
            answer = next(api._chat_turn(
                conversation, "อีกเหตุหนึ่ง น้ำท่วมหน้าบ้าน", None, None, "", "", {}, {}, False,
            ))

        self.assertIn("กดแชตใหม่", answer["data"]["reply"])
        incident.refresh_from_db()
        self.assertEqual(incident.problem, "คนติดลิฟต์")
        self.assertEqual(incident.explicit_request, "ขอความช่วยเหลือด่วน")
