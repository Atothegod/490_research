import csv
import json
import re
import uuid
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from incidents.models import Conversation, Incident, Resource
from incidents.resource_catalog import RESOURCE_CATALOG


DATA = Path(__file__).resolve().parents[2] / "data"
NAMESPACE = uuid.UUID("ecb835de-b51f-4265-aaf0-4081a7ffbfb1")
START = datetime(2026, 1, 1, 8, tzinfo=ZoneInfo("Asia/Bangkok"))
# Demo staging point for resources whose actual depot coordinates are missing.
HAT_YAI_STAGING = ("7.001800", "100.470800")
BASE_RESOURCE_CSV = DATA / "songkhla_resources_2569.csv"
OPTIMIZER_DEMO = DATA / "songkhla_optimizer_demo.json"
# Simulated staging locations, based on coordinates from the local mock fixtures.
REINFORCEMENT_HUBS = {
    "HY": ("คลองแห", "หาดใหญ่", "7.060530", "100.474165"),
    "MS": ("เขารูปช้าง", "เมืองสงขลา", "7.198618", "100.595691"),
    "SD": ("พังลา", "สะเดา", "6.636455", "100.422482"),
}
# Pump, boat and truck totals follow the published flood response scale.
# The split between hubs and all other quantities are scenario assumptions.
REINFORCEMENT_STOCK = (
    ("PUMP", "เครื่องสูบน้ำ", (36, 22, 18)),
    ("BOAT", "เรือท้องแบน", (15, 8, 6)),
    ("TRUCK", "รถยกสูง", (26, 14, 12)),
    ("WATER", "รถบรรทุกน้ำ", (7, 5, 4)),
    ("EMS", "ทีมแพทย์ฉุกเฉิน (EMS)", (6, 4, 3)),
    ("GEN", "เครื่องกำเนิดไฟฟ้า", (8, 5, 4)),
    ("RELIEF", "ถุงยังชีพ", (600, 400, 300)),
)
# Administrative areas for demo records whose CSV lists a broad coverage area.
MOCK_RESOURCE_AREAS = {
    "SK-TAC-001": ("คอหงส์", "หาดใหญ่"),
    "SK-TAC-002": ("กระดังงา", "สทิงพระ"),
    "SK-TAC-003": ("บ่อยาง", "เมืองสงขลา"),
    "SK-TAC-004": ("หาดใหญ่", "หาดใหญ่"),
    "SK-TAC-005": ("เขารูปช้าง", "เมืองสงขลา"),
    "SK-TAC-006": ("บางเหรียง", "ควนเนียง"),
    "SK-TAC-007": ("คอหงส์", "หาดใหญ่"),
    "SK-TAC-008": ("หาดใหญ่", "หาดใหญ่"),
    "SK-SUP-001": ("คอหงส์", "หาดใหญ่"),
}
SCENARIOS = (
    ("น้ำท่วมขัง", "น้ำท่วมขังในชุมชน ต้องการสูบน้ำออก", "เครื่องสูบน้ำ", 2, "MEDIUM"),
    ("ขาดน้ำสะอาด", "น้ำประปาใช้ไม่ได้ ต้องการรถบรรทุกน้ำ", "รถบรรทุกน้ำ", 1, "MEDIUM"),
    ("ติดค้างในพื้นที่น้ำท่วม", "น้ำสูงและรถเข้าไม่ได้ ต้องการเรืออพยพ", "เรือท้องแบน", 1, "HIGH"),
    ("ต้องการความช่วยเหลือฉุกเฉิน", "เส้นทางถูกตัด ต้องการทีมเคลื่อนที่เร็ว", "ชุดปฏิบัติการเคลื่อนที่เร็ว/อากาศ", 1, "HIGH"),
    ("ต้องการอพยพทางบก", "ต้องการทีมกู้ภัยและรถยกสูงช่วยอพยพ", "รถยกสูง", 1, "HIGH"),
    ("ผู้ป่วยต้องการความช่วยเหลือ", "มีผู้ป่วยอาการทรุด ต้องการทีมแพทย์ฉุกเฉิน", "ทีมแพทย์ฉุกเฉิน (EMS)", 1, "CRITICAL"),
    ("ไฟฟ้าดับ", "ไฟฟ้าดับและต้องการเครื่องกำเนิดไฟฟ้า", "เครื่องกำเนิดไฟฟ้า", 1, "HIGH"),
    ("ต้องการศูนย์พักพิง", "บ้านถูกน้ำท่วม ต้องการจุดพักพิงชั่วคราว", "ศูนย์พักพิงชั่วคราว", 1, "LOW"),
    ("อาหารใกล้หมด", "อาหารใกล้หมด ต้องการถุงยังชีพ", "ถุงยังชีพ", 1, "LOW"),
    ("ถนนเข้าไม่ได้", "สะพานชำรุด รถบรรทุกผ่านไม่ได้", "", 0, "HIGH"),
)


def read_resources(path, use_mock_coordinates):
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.reader(source)
        for header in rows:
            if "Resource_ID" in header:
                break
        else:
            raise CommandError("CSV has no Resource_ID header")
        records = []
        seen = set()
        for values in rows:
            if not any(value.strip() for value in values):
                continue
            row = {key: value.strip() for key, value in zip(header, values)}
            resource_id = row["Resource_ID"]
            kind = row["Kind (ชนิด)"]
            quantity, unit = row["Qty / Unit"].split(maxsplit=1)
            status = row["Status"]
            if not resource_id or len(resource_id) > 20 or resource_id in seen:
                raise CommandError(f"Invalid or duplicate resource ID: {resource_id}")
            if RESOURCE_CATALOG.get(kind) != unit or not quantity.isdecimal() or status not in {"Available", "Assigned"}:
                raise CommandError(f"Invalid kind, quantity, unit or status for {resource_id}")
            seen.add(resource_id)
            area = row["Area / Location (พื้นที่รับผิดชอบ/ที่ตั้ง)"]
            coordinates = re.search(r"Lat:\s*(-?\d+(?:\.\d+)?),\s*Long:\s*(-?\d+(?:\.\d+)?)", area)
            mock = coordinates is None and use_mock_coordinates and status == "Available"
            lat, lon = coordinates.groups() if coordinates else HAT_YAI_STAGING if mock else (None, None)
            tambon_match = re.search(r"ต\.([^\s,()]+)", area)
            amphoes = re.findall(r"อ\.([^\s,()]+)", area)
            default_tambon, default_amphoe = MOCK_RESOURCE_AREAS.get(resource_id, ("", ""))
            tambon = tambon_match.group(1) if tambon_match else default_tambon
            amphoe = amphoes[0] if len(amphoes) == 1 else default_amphoe
            if not tambon or not amphoe:
                raise CommandError(f"Missing tambon or amphoe for {resource_id}")
            records.append((resource_id, {
                "resource_name": kind, "category": row["Category"],
                "specification": row["Type / Spec (ขนาด/ขีดความสามารถ)"],
                "quantity": int(quantity), "unit": unit,
                "owner_agency": row["Owner_Agency (ต้นสังกัด)"],
                "area_location": area,
                "coordinator_contact": row["Coordinator & Contact (ผู้ประสานงาน/วิทยุ)"],
                "status": status, "province": "สงขลา",
                "tambon": tambon, "amphoe": amphoe,
                "latitude": Decimal(lat) if lat else None, "longitude": Decimal(lon) if lon else None,
                "mock_coordinates": mock,
            }))
        if not records:
            raise CommandError("Resource CSV contains no records")
        return records


def make_incidents():
    with (DATA / "mock_incidents_hatyai_100.csv").open(encoding="utf-8-sig", newline="") as source:
        locations = list(csv.DictReader(source))[:50]
    if len(locations) != 50:
        raise CommandError("Need 50 incident locations for the mock dataset")
    for number, row in enumerate(locations, start=1):
        scenario = (number - 1) % len(SCENARIOS)
        problem, detail, resource, quantity, priority = SCENARIOS[scenario]
        road_constraint = scenario == 9
        people = 0 if road_constraint else 1 + number % 8
        request = "" if road_constraint else detail.split("ต้องการ", 1)[1]
        yield f"SK-MOCK-{number:03d}", {
            "reported_at": START + timedelta(minutes=3 * (number - 1)),
            "latitude": Decimal(row["lat"]), "longitude": Decimal(row["lon"]),
            "tambon": row["tambon"], "amphoe": row["amphoe"], "province": row["province"],
            "location": row["location"], "problem": problem,
            "problem_desc": f"{detail} มีผู้ได้รับผลกระทบ {people} คน",
            "priority": priority, "affected_people": people, "explicit_request": request,
            "inferred_resource": resource, "qty_needed": quantity,
            "vulnerable_groups": {"patient": 1} if scenario == 5 else {},
            "vulnerable_people": ["ผู้ป่วย"] if scenario == 5 else [],
            "access_constraints": ["CONSTRAINT_NO_TRUCK"] if road_constraint else [],
        }


def make_reinforcements():
    for index, (hub, (tambon, amphoe, lat, lon)) in enumerate(REINFORCEMENT_HUBS.items()):
        for code, kind, quantities in REINFORCEMENT_STOCK:
            yield f"SK-SIM-{hub}-{code}", {
                "resource_name": kind,
                "category": "Support" if code in {"GEN", "RELIEF"} else "Tactical",
                "specification": "ทรัพยากรเสริมสำหรับสถานการณ์จำลอง",
                "quantity": quantities[index], "unit": RESOURCE_CATALOG[kind],
                "owner_agency": "ศูนย์ระดมทรัพยากรจำลอง",
                "area_location": f"จุดรวมพลจำลอง ต.{tambon} อ.{amphoe} จ.สงขลา",
                "coordinator_contact": "",
                "status": "Available", "province": "สงขลา",
                "tambon": tambon, "amphoe": amphoe,
                "latitude": Decimal(lat), "longitude": Decimal(lon),
                "mock_coordinates": True,
            }


def add_optimizer_demo(resources):
    with OPTIMIZER_DEMO.open(encoding="utf-8") as source:
        data = json.load(source)
    by_id = dict(resources)
    for resource_id, (mode, payload, weight) in data["transport"].items():
        by_id[resource_id].update(
            transport_mode=mode, payload_kg_per_unit=payload, weight_kg_per_unit=weight,
        )

    staging_locations = {
        **REINFORCEMENT_HUBS,
        "STG": ("หาดใหญ่", "หาดใหญ่", *HAT_YAI_STAGING),
    }
    for hub, (truck_payload, boat_payload) in data["trial_payloads"].items():
        tambon, amphoe, lat, lon = staging_locations[hub]
        for code, kind, mode, payload, weight in (
            ("TRUCK", "รถยกสูง", "ROAD", truck_payload, 3500),
            ("BOAT", "เรือท้องแบน", "WATER", boat_payload, 250),
        ):
            resources.append((f"SK-TRIAL-{hub}-{code}", {
                "resource_name": kind, "category": "Tactical",
                "specification": "ยานพาหนะเสริมจำลองสำหรับทดสอบระบบ ค่าความจุเป็นสมมติฐาน",
                "quantity": 1, "unit": RESOURCE_CATALOG[kind], "status": "Available",
                "owner_agency": "ศูนย์ระดมทรัพยากรจำลอง", "area_location": f"จุดทดลอง {hub}",
                "coordinator_contact": "", "province": "สงขลา", "tambon": tambon, "amphoe": amphoe,
                "latitude": Decimal(lat), "longitude": Decimal(lon), "mock_coordinates": True,
                "transport_mode": mode, "payload_kg_per_unit": payload, "weight_kg_per_unit": weight,
            }))


class Command(BaseCommand):
    help = "Seed 50 synthetic incidents and import the Songkhla resource inventory"

    def add_arguments(self, parser):
        parser.add_argument("--resources", type=Path, help="Use a custom CSV in place of the bundled stock and scenario reinforcements")
        parser.add_argument("--mock-coordinates", action="store_true")
        parser.add_argument("--optimizer-demo", action="store_true",
                            help="Load the checked-in 42-row CP-SAT demo with transport data and simulated coordinates")
        parser.add_argument("--replace-legacy-resources", action="store_true")
        parser.add_argument("--dry-run", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            resource_path = options["resources"]
            optimizer_demo = options["optimizer_demo"]
            if optimizer_demo and resource_path is not None:
                raise CommandError("--optimizer-demo requires the bundled stock and cases")
            resources = read_resources(resource_path or BASE_RESOURCE_CSV,
                                       options["mock_coordinates"] or optimizer_demo)
            if resource_path is None:
                resources.extend(make_reinforcements())
            if optimizer_demo:
                add_optimizer_demo(resources)
            incidents = list(make_incidents())
            legacy_ids = []
            if options["replace_legacy_resources"]:
                with (DATA / "mock_resources_tambon_songkhla_100.csv").open(encoding="utf-8-sig", newline="") as source:
                    legacy_ids = [row["resource_id"] for row in csv.DictReader(source)]
        except (OSError, KeyError, ValueError) as exc:
            raise CommandError(f"Could not read mock data: {exc}") from exc

        status_counts = Counter(row["status"] for _, row in resources)
        mock_count = sum(row["mock_coordinates"] for _, row in resources)
        self.stdout.write(
            f"Incidents: {len(incidents)}; resources: {len(resources)} "
            f"({status_counts['Available']} Available, {status_counts['Assigned']} Assigned); "
            f"mock coordinates: {mock_count}"
        )
        if options["dry_run"]:
            return

        imported_ids = [resource_id for resource_id, _ in resources]
        if legacy_ids:
            archived = Resource.objects.filter(resource_id__in=legacy_ids).exclude(
                resource_id__in=imported_ids,
            ).exclude(status="Archived").update(status="Archived")
            self.stdout.write(f"Archived legacy fixture resources: {archived}")
        for resource_id, defaults in resources:
            Resource.objects.update_or_create(resource_id=resource_id, defaults=defaults)
        for incident_id, defaults in incidents:
            conversation, _ = Conversation.objects.get_or_create(id=uuid.uuid5(NAMESPACE, incident_id))
            Incident.objects.update_or_create(
                external_incident_id=incident_id,
                defaults={**defaults, "conversation": conversation},
            )
        self.stdout.write(self.style.SUCCESS("Songkhla mock data saved"))
