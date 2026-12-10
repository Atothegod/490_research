from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from incidents.models import Resource
from incidents.resource_catalog import RESOURCE_CATALOG


HUBS = {
    "HY": ("หาดใหญ่", "คอหงส์", "7.060530", "100.474165"),
    "MS": ("เมืองสงขลา", "เขารูปช้าง", "7.198618", "100.595691"),
    "SD": ("สะเดา", "พังลา", "6.636455", "100.422482"),
}


class Command(BaseCommand):
    help = "Add explicit demo fleet capacity and cargo weights to Songkhla central stock."

    @transaction.atomic
    def handle(self, *args, **options):
        for code, (district, tambon, latitude, longitude) in HUBS.items():
            fleet_id = f"SK-PD-{code}-FLEET"
            Resource.objects.update_or_create(resource_id=fleet_id, defaults={
                "resource_name": "รถบรรทุกสำหรับคลังจำลอง",
                "quantity": 12, "unit": "คัน", "province": "สงขลา",
                "amphoe": district, "tambon": tambon,
                "latitude": Decimal(latitude), "longitude": Decimal(longitude),
                "status": "Available", "provincial_stock": True, "mock_coordinates": True,
                "transport_mode": "ROAD", "payload_kg_per_unit": Decimal("18000"),
                "weight_kg_per_unit": Decimal("8000"),
                "owner_agency": "ข้อมูลจำลองเพื่อสาธิต", "specification": "รถบรรทุกจำลอง 18 ตัน",
                "area_location": f"คลังส่วนกลางจำลอง อ.{district}",
            })
            self.stdout.write(f"Configured demo fleet at {district}")
