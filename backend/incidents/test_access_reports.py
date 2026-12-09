from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .access_reports import record_access_report
from .models import AccessReport, Conversation, Incident, ResourcePlanDraft


class PlanAccessAlertTests(TestCase):
    def setUp(self):
        self.incident = Incident.objects.create(
            conversation=Conversation.objects.create(),
            latitude=Decimal("7.0000000"), longitude=Decimal("100.5000000"),
            problem="สะพานขาด",
        )
        self.draft = ResourcePlanDraft.objects.create(payload={
            "dispatch_steps": [
                {"incident_id": 51, "incident_lat": 7.001, "incident_lon": 100.5, "resource_id": "S"},
                {"incident_id": 52, "incident_lat": 7.1, "incident_lon": 100.5, "resource_id": "S"},
            ],
        })
        session = self.client.session
        session["portal_role"] = "staff"
        session.save()
        self.document = reverse("resource_plan_document", args=[self.draft.pk])
        self.status = reverse("resource_plan_status", args=[self.draft.pk])

    def test_gate_avoids_unrelated_uncertain_and_duplicate_reports(self):
        for message in ("ต้องการอาหาร", "ถ้าสะพานขาดทำอย่างไร"):
            self.assertFalse(record_access_report(self.incident, message)["should_check_plan_impact"])
        self.assertFalse(AccessReport.objects.exists())
        self.incident.is_same_as_login_location = False
        self.assertFalse(record_access_report(self.incident, "สะพานขาด")["should_check_plan_impact"])
        self.incident.is_same_as_login_location = True
        self.assertTrue(record_access_report(self.incident, "สะพานขาด")["should_check_plan_impact"])
        self.assertFalse(record_access_report(self.incident, "สะพานขาด")["should_check_plan_impact"])
        self.assertEqual(AccessReport.objects.count(), 1)

    def test_new_report_alerts_open_approved_plan_only(self):
        self.assertEqual(self.client.get(self.document).context["access_alerts"], [])
        self.assertRedirects(self.client.post(self.status, {"action": "approve"}), self.document)
        record_access_report(self.incident, "สะพานขาด")
        alerts = self.client.get(self.document).context["access_alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["incident_ids"], [51])
        AccessReport.objects.update(status=AccessReport.Status.RESOLVED)
        self.assertEqual(self.client.get(self.document).context["access_alerts"], [])
        AccessReport.objects.update(status=AccessReport.Status.REPORTED,
                                    updated_at=timezone.now() - timedelta(days=2))
        self.assertEqual(self.client.get(self.document).context["access_alerts"], [])
        AccessReport.objects.update(updated_at=timezone.now())
        self.assertRedirects(self.client.post(self.status, {"action": "close"}), self.document)
        self.assertEqual(self.client.get(self.document).context["access_alerts"], [])
        self.assertEqual(self.client.post(self.status, {"action": "approve"}).status_code, 409)
