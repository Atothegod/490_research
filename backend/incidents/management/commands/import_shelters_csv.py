import csv
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from incidents.models import Shelter


class Command(BaseCommand):
    help = "Import shelter rows from CSV, updating existing records by resource_id."

    def add_arguments(self, parser):
        parser.add_argument("csv_path")

    @transaction.atomic
    def handle(self, *args, **options):
        path = Path(options["csv_path"])
        with path.open(encoding="utf-8-sig", newline="") as source:
            rows = list(csv.DictReader(source))

        ids = [row.get("resource_id", "").strip() for row in rows]
        if any(not value for value in ids):
            raise CommandError("CSV contains an empty resource_id")
        if len(ids) != len(set(ids)):
            raise CommandError("CSV contains duplicate resource_id values")

        created = updated = 0
        status_map = {"ACTIVE": Shelter.Status.ACTIVE, "INACTIVE": Shelter.Status.INACTIVE}
        for row, resource_id in zip(rows, ids):
            status_text = row.get("status", "").strip().upper()
            if status_text not in status_map:
                raise CommandError(f"Invalid status for {resource_id}: {status_text}")
            defaults = {
                "resource_name": row.get("resource_name", "").strip(),
                "area_location": row.get("area_location", "").strip(),
                "tambon": row.get("tambon", "").strip(),
                "amphoe": row.get("amphoe", "").strip(),
                "province": row.get("province", "").strip(),
                "latitude": row.get("latitude", "").strip() or None,
                "longitude": row.get("longitude", "").strip() or None,
                "owner_agency": row.get("owner_agency", "").strip(),
                "contact": (row.get("contact") or row.get("coordinator_contact") or "").strip(),
                "quantity": int(row.get("quantity", "").strip() or 0),
                "status": status_map[status_text],
                "mock_coordinates": row.get("mock_coordinates", "FALSE").strip().lower() == "true",
                "transport_mode": row.get("transport_mode", "").strip() or None,
            }
            _, was_created = Shelter.objects.update_or_create(resource_id=resource_id, defaults=defaults)
            created += was_created
            updated += not was_created
        self.stdout.write(self.style.SUCCESS(f"Imported {created} new, updated {updated}"))
