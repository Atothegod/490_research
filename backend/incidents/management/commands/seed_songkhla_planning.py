import json
import uuid
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from random import Random

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from incidents.admin_geography import province_boundaries
from incidents.models import Conversation, Incident, Resource
from incidents.resource_catalog import RESOURCE_CATALOG

from .seed_songkhla_mock import DATA, NAMESPACE, REINFORCEMENT_HUBS, SCENARIOS


class Command(BaseCommand):
    help = "Add synthetic active cases and provincial stock for the Songkhla planning demo."

    def add_arguments(self, parser):
        parser.add_argument("--count", default=10000, type=int)

    @transaction.atomic
    def handle(self, *args, **options):
        count = options["count"]
        if not 1 <= count <= 100000:
            raise CommandError("--count must be between 1 and 100000")
        hubs = json.loads((DATA / "songkhla_plan_hubs.json").read_text())
        areas = [(district, tambon, hubs[f"{district}/{tambon}"]["point"])
                 for tambon, district, _ in province_boundaries("สงขลา")
                 if f"{district}/{tambon}" in hubs and district in hubs]
        if not areas:
            raise CommandError("No Songkhla planning hubs found")
        areas.sort()
        rng = Random(490)
        rng.shuffle(areas)
        now = timezone.now()
        existing = set(Incident.objects.filter(external_incident_id__startswith="SK-PLAN-DEMO-")
                       .values_list("external_incident_id", flat=True))
        distribution = Counter()
        added = 0
        for start in range(0, count, 1000):
            conversations, incidents = [], []
            for index in range(start, min(count, start + 1000)):
                reference = f"SK-PLAN-DEMO-{index + 1:06}"
                district, tambon, (lon, lat) = areas[index % len(areas)]
                distribution[district] += 1
                scenario = rng.choices(range(8), weights=[4, 5, 4, 4, 2, 3, 74, 4])[0]
                problem, detail, resource, quantity, priority = SCENARIOS[(0, 1, 2, 4, 5, 6, 8, 7)[scenario]]
                reported_at = now - timedelta(minutes=rng.randrange(24 * 60))
                if reference in existing:
                    continue
                conversation = Conversation(id=uuid.uuid5(NAMESPACE, reference))
                conversations.append(conversation)
                incidents.append(Incident(
                    conversation=conversation, external_incident_id=reference,
                    province="สงขลา", amphoe=district, tambon=tambon,
                    longitude=Decimal(str(lon)), latitude=Decimal(str(lat)), reported_at=reported_at,
                    location=f"จุดแจ้งเหตุจำลอง ต.{tambon} อ.{district}",
                    problem=problem, problem_desc=detail, priority=priority,
                    inferred_resource=resource, qty_needed=quantity, status=Incident.Status.REPORTED,
                ))
            Conversation.objects.bulk_create(conversations, ignore_conflicts=True)
            Incident.objects.bulk_create(incidents, ignore_conflicts=True)
            added += len(incidents)

        created = 0
        for code, name, total in (
            ("KIT", "ถุงยังชีพ", max(16, count * 45 // 100)),
            ("PUMP", "เครื่องสูบน้ำ", 96),
            ("GEN", "เครื่องกำเนิดไฟฟ้า", 60),
            ("WATER", "รถบรรทุกน้ำ", 36),
            ("TRUCK", "รถยกสูง", 48),
            ("BOAT", "เรือท้องแบน", 32),
        ):
            for index, (hub, (tambon, district, lat, lon)) in enumerate(REINFORCEMENT_HUBS.items()):
                quantity = total // len(REINFORCEMENT_HUBS) + (index < total % len(REINFORCEMENT_HUBS))
                _, new = Resource.objects.get_or_create(
                    resource_id=f"SK-PD-{hub}-{code}", defaults={
                        "resource_name": name, "quantity": quantity, "unit": RESOURCE_CATALOG[name],
                        "province": "สงขลา", "amphoe": district, "tambon": tambon,
                        "latitude": Decimal(lat), "longitude": Decimal(lon), "status": "Available",
                        "provincial_stock": True, "mock_coordinates": True,
                        "owner_agency": "คลังส่วนกลางจำลอง", "area_location": f"จุดรวมพลจำลอง ต.{tambon}",
                    },
                )
                created += new
        self.stdout.write(f"Added {added} demo cases across {len(distribution)} districts and {created} stock rows.")
