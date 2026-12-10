import csv
from pathlib import Path

from django.core.management.base import BaseCommand

from incidents.models import Resource

# Alternate CSV header names mapped to Resource fields.
HEADER_ALIASES = {"sub-district": "tambon", "district": "amphoe"}


class Command(BaseCommand):
    help = "Import Resource rows from a CSV, updating by resource_id without duplicates."

    def add_arguments(self, parser):
        parser.add_argument("csv_path")

    def handle(self, *args, **options):
        path = Path(options["csv_path"])
        created = updated = 0
        seen = set()
        with path.open(encoding="utf-8-sig", newline="") as source:
            for row in csv.DictReader(source):
                resource_id = row["resource_id"].strip()
                if not resource_id or resource_id in seen:
                    continue
                seen.add(resource_id)
                defaults = {
                    HEADER_ALIASES.get(key.strip(), key.strip()): (value or "").strip()
                    # The CSV's id belongs to the source database. Preserve Django's primary key.
                    for key, value in row.items() if key and key.strip() not in {"id", "resource_id"}
                }
                defaults["status"] = defaults.get("status") or "Available"
                for key in ("latitude", "longitude", "transport_mode", "payload_kg_per_unit", "weight_kg_per_unit"):
                    if not defaults.get(key):
                        defaults[key] = None
                # payload/weight must be > 0 or null (DB constraint); 0 in the CSV means "not allocated".
                for key in ("payload_kg_per_unit", "weight_kg_per_unit"):
                    if defaults[key] is not None and float(defaults[key]) <= 0:
                        defaults[key] = None
                for key in ("latitude", "longitude"):
                    if defaults[key] is not None:
                        defaults[key] = float(defaults[key])
                defaults["mock_coordinates"] = str(defaults["mock_coordinates"]).lower() == "true"
                defaults["quantity"] = int(defaults["quantity"] or 0)
                obj, was_created = Resource.objects.update_or_create(resource_id=resource_id, defaults=defaults)
                created += was_created
                updated += not was_created
        self.stdout.write(self.style.SUCCESS(f"Imported {created} new, updated {updated}"))
