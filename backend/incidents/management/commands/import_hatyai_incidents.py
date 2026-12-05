import csv
import uuid
from decimal import Decimal
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from incidents.models import Conversation, Incident


NAMESPACE = uuid.UUID("5cd25c02-0806-4e56-aabe-ad437e9a5687")


class Command(BaseCommand):
    help = "Import idempotent mock incidents restricted to Amphoe Hat Yai from CSV"

    def add_arguments(self, parser):
        default_path = Path(__file__).resolve().parents[2] / "data" / "mock_incidents_hatyai_100.csv"
        parser.add_argument("csv_path", nargs="?", default=str(default_path))

    @transaction.atomic
    def handle(self, *args, **options):
        path = Path(options["csv_path"])
        if not path.exists():
            raise CommandError(f"CSV not found: {path}")
        created = updated = 0
        with path.open("r", encoding="utf-8-sig", newline="") as source:
            for row_number, row in enumerate(csv.DictReader(source), start=2):
                if row.get("amphoe", "").strip() != "หาดใหญ่" or row.get("province", "").strip() != "สงขลา":
                    raise CommandError(f"Row {row_number} is outside Hat Yai district")
                case_id = row["case_id"].strip()
                conversation, _ = Conversation.objects.get_or_create(id=uuid.uuid5(NAMESPACE, case_id))
                defaults = {
                    "latitude": Decimal(row["lat"]),
                    "longitude": Decimal(row["lon"]),
                    "tambon": row["tambon"].strip(),
                    "amphoe": "หาดใหญ่",
                    "province": "สงขลา",
                    "location": row["location"].strip(),
                    "priority": row["priority"].strip(),
                    "problem": row["problem"].strip(),
                    "vulnerable_people": [value.strip() for value in row["vulnerable_people"].split("|") if value.strip()],
                    "is_same_as_login_location": True,
                }
                _, was_created = Incident.objects.update_or_create(conversation=conversation, defaults=defaults)
                created += int(was_created)
                updated += int(not was_created)
        self.stdout.write(self.style.SUCCESS(f"Imported {created + updated} Hat Yai incidents: {created} created, {updated} updated"))
