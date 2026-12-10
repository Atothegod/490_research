from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Sum

from incidents.models import Incident, Resource
from incidents.resource_catalog import FIXED_RESOURCE_TYPES, RESOURCE_CATALOG

from .configure_songkhla_demo_transport import HUBS


DEMO_WEIGHTS = {"ถุงยังชีพ": 5, "เครื่องสูบน้ำ": 80, "เครื่องกำเนิดไฟฟ้า": 120}


class Command(BaseCommand):
    help = "Raise available central stock to 85% of recorded active demand using demo inventory."

    @transaction.atomic
    def handle(self, *args, **options):
        provinces = ("สงขลา", "จ.สงขลา")
        demand = dict(
            Incident.objects.filter(province__in=provinces, qty_needed__gt=0)
            .exclude(status__in=(Incident.Status.RESOLVED, Incident.Status.DISPATCHED))
            .values_list("inferred_resource").annotate(total=Sum("qty_needed"))
        )
        central = Resource.objects.filter(
            province__in=provinces, provincial_stock=True, status="Available",
            latitude__isnull=False, longitude__isnull=False,
        )
        for index, (name, unit) in enumerate(RESOURCE_CATALOG.items(), start=1):
            requested = demand.get(name, 0)
            if not requested or name in FIXED_RESOURCE_TYPES:
                continue
            target = (requested * 85 + 99) // 100
            stock = central.filter(resource_name=name, unit__in=(unit, ""))
            current = sum(stock.select_for_update().values_list("quantity", flat=True))
            added = max(0, target - current)
            share, remainder = divmod(added, len(HUBS))
            for position, (code, (district, tambon, lat, lon)) in enumerate(HUBS.items()):
                increment = share + (position < remainder)
                if not increment:
                    continue
                row, _ = Resource.objects.select_for_update().get_or_create(
                    resource_id=f"SK-DEMO85-{index}-{code}", defaults={
                        "resource_name": name, "unit": unit, "province": provinces[0],
                        "amphoe": district, "tambon": tambon, "latitude": lat, "longitude": lon,
                        "provincial_stock": True, "mock_coordinates": True, "status": "Available",
                        "weight_kg_per_unit": DEMO_WEIGHTS.get(name),
                        "owner_agency": "คลังส่วนกลางจำลอง", "area_location": f"คลังจำลอง อ.{district}",
                    },
                )
                row.quantity += increment
                row.save(update_fields=["quantity"])
            self.stdout.write(f"{name}: demand={requested} stock={current}+{added}={current + added}")
