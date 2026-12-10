from collections import Counter
from uuid import uuid4

from ..models import Resource
from .v2.province_plan import _planning_hubs


class StockChanged(Exception):
    pass


def apply_stock_transfer(draft):
    """Called inside the plan approval transaction, with its draft row locked."""
    if draft.payload.get("plan_mode") != "dispatch" or not draft.payload.get("staged"):
        return

    quotas = list(draft.quotas.filter(tambon="").order_by("pk"))
    amounts = Counter()
    for quota in quotas:
        amounts[quota.stock_id] += quota.reserved_quantity
    if draft.district:
        amounts.clear()
        for dispatches in draft.case_results.filter(allocated__gt=0).values_list("dispatches", flat=True).iterator():
            for step in dispatches:
                amounts[step["stock_id"]] += step["quantity"]

    sources = Resource.objects.select_for_update().filter(
        resource_id__in=amounts, provincial_stock=not bool(draft.district), status="Available",
        province__in=(draft.province, f"จ.{draft.province}"),
    ).order_by("pk")
    if draft.district:
        sources = sources.filter(amphoe=draft.district)
    sources = {row.resource_id: row for row in sources}
    if any(key not in sources or sources[key].quantity < count for key, count in amounts.items()):
        raise StockChanged
    for key, count in amounts.items():
        sources[key].quantity -= count
    Resource.objects.bulk_update(sources.values(), ["quantity"])

    if not draft.district:
        hubs = _planning_hubs()
        for quota in quotas:
            source = sources[quota.stock_id]
            lon, lat = hubs[quota.amphoe]
            quota.receipt = Resource.objects.create(
                resource_id=f"IN-{uuid4().hex[:17]}", resource_name=source.resource_name,
                province=draft.province, amphoe=quota.amphoe, tambon="", status="Available",
                quantity=quota.reserved_quantity, unit=source.unit, transport_mode=source.transport_mode,
                weight_kg_per_unit=source.weight_kg_per_unit, payload_kg_per_unit=source.payload_kg_per_unit,
                category=source.category, latitude=round(lat, 7), longitude=round(lon, 7),
                specification=source.specification, area_location=f"จุดรับของอำเภอ {quota.amphoe}",
            )
        draft.quotas.bulk_update(quotas, ["receipt"])
