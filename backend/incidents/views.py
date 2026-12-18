import csv
import io
import json
import os
from pathlib import Path

import requests
import mimetypes
from django.db import transaction
from django.db.models import Max, Sum
from django.http import FileResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from .access import require_role
from .admin_geography import district_boundaries, province_boundaries
from .models import Incident, Resource, Shelter, TaxonomyRun
from .resource_catalog import RESOURCE_CATALOG
from .taxonomy_response import matched_assignments, normalize_taxonomy, store_taxonomy

mimetypes.add_type("image/svg+xml", ".svg", True)


def _run_summary(run, *, include_model=True):
    summary = {
        "id": run.id,
        "version": run.version,
        "status": run.status,
        "prompt": run.prompt,
        "source_incident_count": run.source_incident_count,
        "area_scope": run.metadata.get("area_scope") or {},
        "category_count": run.categories.count(),
        "created_at": timezone.localtime(run.created_at).isoformat(),
        "published_at": timezone.localtime(run.published_at).isoformat() if run.published_at else None,
    }
    if include_model:
        summary["model_name"] = run.model_name
    return summary


@require_GET
def shelters(request):
    rows = Shelter.objects.filter(status=Shelter.Status.ACTIVE)
    shelters = [{
        "name": row.resource_name,
        "address": row.area_location or " ".join(filter(None, [row.tambon, row.amphoe, row.province])),
        "tambon": row.tambon,
        "amphoe": row.amphoe,
        "province": row.province,
        "lat": float(row.latitude) if row.latitude is not None and not row.mock_coordinates else None,
        "lon": float(row.longitude) if row.longitude is not None and not row.mock_coordinates else None,
    } for row in rows]
    logo_svg = (
        Path(__file__).resolve().parent / "static" / "incidents" / "natee-thinking.svg"
    ).read_text()
    return render(
        request,
        "incidents/shelters.html",
        {
            "shelters": shelters,
            "shelter_logo_svg": mark_safe(logo_svg),
        },
    )


@require_GET
def shelter_logo(request):
    base = Path(__file__).resolve().parent / "static" / "incidents"
    if request.path.endswith(".png"):
        return FileResponse(
            (base / "line-oa-profile-noring.png").open("rb"), content_type="image/png"
        )
    return FileResponse(
        (base / "natee-thinking.svg").open("rb"), content_type="image/svg+xml"
    )


def dashboard(request, *, province="สงขลา", amphoe="", tambon="", plan=None, plan_parent=None, can_draft=False, plan_choices=(), district_actions=None):
    reports_tab = request.GET.get("tab") == "reports"
    cases = Incident.objects.filter(province__in=(province, f"จ.{province}"))
    inventory = Resource.objects.filter(province__in=(province, f"จ.{province}"))
    if amphoe:
        cases, inventory = cases.filter(amphoe=amphoe), inventory.filter(amphoe=amphoe)
    if tambon:
        cases, inventory = cases.filter(tambon=tambon), inventory.filter(tambon=tambon)
    preview_run_id = request.GET.get("preview_run")
    published = TaxonomyRun.objects.filter(id=preview_run_id, status="DRAFT").first() if preview_run_id else TaxonomyRun.objects.filter(status="PUBLISHED").first()
    preview_mode = bool(preview_run_id and published)
    classifications = {}
    if published:
        classifications = {
            row.incident_id: {
                "category_id": row.category_id,
                "cluster_id": row.category.external_cluster_id,
                "name": row.category.name,
                "color": row.category.color,
            }
            for row in published.classifications.select_related("category")
        }
    report_rows = cases if reports_tab or tambon or preview_mode else cases.none()
    incidents = [{
        "id": row.id,
        "lat": float(row.latitude) if row.latitude is not None else None,
        "lon": float(row.longitude) if row.longitude is not None else None,
        "priority": row.priority,
        "tambon": row.tambon,
        "amphoe": row.amphoe,
        "province": row.province,
        "location": row.location,
        "problem": row.problem,
        "taxonomy": classifications.get(row.id),
        "updated_at": timezone.localtime(row.updated_at).isoformat(),
    } for row in report_rows]
    categories = list(published.categories.values("id", "name", "color")) if published else []
    center_map = {}
    for resource in inventory.filter(pk__in=Resource.mapped_available().values("pk")):
        key = (float(resource.latitude), float(resource.longitude))
        center = center_map.setdefault(key, {
            "id": f"center-{len(center_map) + 1}", "lat": key[0], "lon": key[1],
            "tambons": set(), "amphoes": set(), "province": resource.province,
            "total_stock": 0, "resources": {},
        })
        center["tambons"].add(resource.tambon)
        center["amphoes"].add(resource.amphoe)
        center["total_stock"] += resource.quantity
        center["resources"][resource.resource_name] = center["resources"].get(resource.resource_name, 0) + resource.quantity
    resource_centers = [{
        **center, "tambons": sorted(center["tambons"]), "amphoes": sorted(center["amphoes"]),
        "resources": [{"name": name, "quantity": quantity} for name, quantity in sorted(center["resources"].items())],
    } for center in center_map.values()]
    hubs = json.loads((Path(__file__).parent / "data" / "songkhla_plan_hubs.json").read_text())
    area_field = "tambon" if amphoe else "amphoe"
    balances = {}
    for row in inventory.filter(provincial_stock=False, status="Available").values(
        area_field, "resource_name", "unit",
    ).annotate(total=Sum("quantity")):
        key = row[area_field], row["resource_name"], row["unit"] or RESOURCE_CATALOG.get(row["resource_name"], "")
        balances[key] = balances.get(key, 0) + row["total"]
    areas = {}
    for subdistrict, district, polygons in province_boundaries(province):
        if (amphoe and district != amphoe) or (tambon and subdistrict != tambon):
            continue
        name = subdistrict if amphoe else district
        key = f"{district}/{subdistrict}" if amphoe else district
        area = areas.setdefault(name, {"name": name, "amphoe": district, "tambon": subdistrict if amphoe else "",
                                      "point": hubs.get(key, {}).get("point"), "needs": [], "polygons": []})
        area["polygons"].extend(polygons)
    demand = cases.exclude(status__in=(Incident.Status.RESOLVED, Incident.Status.DISPATCHED)).exclude(
        inferred_resource="",
    ).filter(qty_needed__gt=0).values(area_field, "inferred_resource").annotate(total=Sum("qty_needed"))
    for row in demand:
        area = areas.get(row[area_field])
        if area:
            kind, quantity = row["inferred_resource"], row["total"]
            unit = RESOURCE_CATALOG.get(kind, "")
            available = balances.get((row[area_field], kind, unit), 0)
            area["needs"].append({"resource": kind, "unit": unit, "needed": quantity,
                                  "available": available, "shortage": max(0, quantity - available)})
    features = [
        {"type": "Feature", "geometry": {"type": "MultiPolygon", "coordinates": area.pop("polygons")},
         "properties": {"name": area["name"], "shortage": sum(x["shortage"] > 0 for x in area["needs"])}}
        for area in areas.values()
    ]
    district_geometry = {"type": "FeatureCollection", "features": [
        feature for feature in district_boundaries(province)
        if not amphoe or feature["properties"]["name"] == amphoe
    ]} if not reports_tab else {"type": "FeatureCollection", "features": []}
    tambon_context = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "MultiPolygon", "coordinates": polygons},
         "properties": {"name": name, "point": hubs.get(f"{district}/{name}", {}).get("point")}}
        for name, district, polygons in province_boundaries(province)
    ]} if not amphoe and not reports_tab else {"type": "FeatureCollection", "features": []}
    district_hubs = [
        {"district": district, "name": hubs[district].get("name") or district,
         "point": hubs[district]["point"]}
        for district in sorted({district for _, district, _ in province_boundaries(province)})
        if hubs.get(district, {}).get("point")
    ] if not (reports_tab or amphoe) and province == "สงขลา" else []
    stage = "tambon" if tambon else "amphoe" if amphoe else "province"
    routes = [step for step in plan.payload.get("route_previews", []) if step.get("stage") == stage
              and (not amphoe or step["amphoe"] == amphoe) and (not tambon or step["tambon"] == tambon)] if plan else []
    return render(request, "incidents/dashboard.html", {
        "reports_tab": reports_tab, "province": province, "incidents": incidents, "resource_centers": resource_centers,
        "published_run": published, "taxonomy_categories": categories, "preview_mode": preview_mode,
        "district_resources": list(areas.values()), "area_geometry": {"type": "FeatureCollection", "features": features},
        "amphoe": amphoe, "tambon": tambon, "plan": plan, "plan_routes": routes, "plan_choices": plan_choices, "district_actions": district_actions or {},
        "district_hubs": district_hubs, "district_geometry": district_geometry, "tambon_context": tambon_context,
        "can_draft": can_draft, "plan_parent": plan_parent,
    })


@require_role("staff")
@ensure_csrf_cookie
def taxonomy_page(request):
    incident_rows = Incident.objects.values(
        "id", "province", "amphoe", "tambon", "priority", "problem",
    )
    runs = [
        _run_summary(run, include_model=False)
        for run in TaxonomyRun.objects.prefetch_related("categories")[:20]
    ]
    published = next((run for run in runs if run["status"] == "PUBLISHED"), None)
    return render(request, "incidents/taxonomy.html", {"incident_rows": incident_rows, "taxonomy_runs": runs, "published_run": published})


@require_role("staff", api=True)
@require_POST
def taxonomy_api(request):
    api_key = os.getenv("TAXONOMY_API_KEY", "").strip()
    api_url = os.getenv("TAXONOMY_API_URL", "http://192.168.24.30:8000/v1/taxonomy")
    if not api_key:
        return JsonResponse({"error": "ยังไม่ได้ตั้งค่า TAXONOMY_API_KEY ในไฟล์ .env"}, status=503)
    try:
        payload = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "รูปแบบ request ไม่ถูกต้อง"}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"error": "รูปแบบ request ไม่ถูกต้อง"}, status=400)
    area_scope = {}
    for field in ("province", "amphoe", "tambon"):
        value = payload.get(field, "")
        if not isinstance(value, str) or len(value) > 120:
            return JsonResponse({"error": "รูปแบบพื้นที่ไม่ถูกต้อง"}, status=400)
        if value:
            area_scope[field] = value
    prompt = str(payload.get("prompt") or "จัดกลุ่มตามประเภทปัญหาและความเร่งด่วน โดยค้นหาจำนวนกลุ่มเอง").strip()
    incidents = list(Incident.objects.filter(**area_scope))
    if not incidents:
        return JsonResponse({"error": "ไม่พบเรื่องร้องเรียนในพื้นที่ที่เลือก"}, status=400)
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=["case_id", "problem"])
    writer.writeheader()
    for incident in incidents:
        writer.writerow({"case_id": incident.id, "problem": incident.problem})
    try:
        response = requests.post(api_url, headers={"X-API-Key": api_key, "ngrok-skip-browser-warning": "true"}, data={"id_column": "case_id", "content_column": "problem", "prompt": prompt}, files={"file": ("data.csv", stream.getvalue().encode("utf-8-sig"), "text/csv")}, timeout=900)
        response.raise_for_status()
        try:
            result = response.json()
        except ValueError:
            return JsonResponse({"error": "Taxonomy API ไม่ได้ตอบกลับเป็น JSON", "detail": response.text[:1000]}, status=502)
    except requests.Timeout:
        return JsonResponse({"error": "Taxonomy API ใช้เวลาเกิน 15 นาที"}, status=504)
    except requests.RequestException as exc:
        detail = getattr(exc.response, "text", "")[:1000] if getattr(exc, "response", None) is not None else str(exc)
        return JsonResponse({"error": "เรียก Taxonomy API ไม่สำเร็จ", "detail": detail}, status=502)
    normalized = normalize_taxonomy(result)
    incident_by_id = {str(row.id): row for row in incidents}
    assignments = list(matched_assignments(normalized, incident_by_id))
    if not assignments:
        return JsonResponse({"error": "Taxonomy API ไม่ส่งกลุ่มและสมาชิกที่เชื่อมกับ Incident ได้"}, status=502)

    with transaction.atomic():
        version = (TaxonomyRun.objects.aggregate(value=Max("version"))["value"] or 0) + 1
        run = TaxonomyRun.objects.create(
            version=version,
            prompt=prompt,
            model_name=str(normalized["metadata"].get("gemini_model") or ""),
            source_incident_count=len(incidents),
            metadata={**normalized["metadata"], "area_scope": area_scope},
            raw_response=result,
        )
        store_taxonomy(run, normalized, incident_by_id, assignments)
    return JsonResponse({"input_count": len(incidents), "prompt": prompt, "run": _run_summary(run), "has_published": TaxonomyRun.objects.filter(status="PUBLISHED").exists(), "result": normalized, "raw_result": result})


@require_role("staff", api=True)
@require_POST
def taxonomy_run_action(request, run_id):
    run = get_object_or_404(TaxonomyRun, id=run_id)
    try:
        action = json.loads(request.body or "{}").get("action")
    except json.JSONDecodeError:
        return JsonResponse({"error": "รูปแบบ request ไม่ถูกต้อง"}, status=400)
    with transaction.atomic():
        run = TaxonomyRun.objects.select_for_update().get(id=run.id)
        if action == "publish":
            if run.status not in {"DRAFT", "ARCHIVED"}:
                return JsonResponse({"error": "เผยแพร่ได้เฉพาะ Draft หรือ Archived"}, status=409)
            if not run.classifications.exists():
                return JsonResponse({"error": "ร่างนี้ไม่มีผลจัดกลุ่มสำหรับเผยแพร่"}, status=409)
            TaxonomyRun.objects.filter(status="PUBLISHED").exclude(id=run.id).update(status="ARCHIVED")
            run.status = "PUBLISHED"
            run.published_at = timezone.now()
            run.save(update_fields=["status", "published_at"])
        elif action == "cancel":
            if run.status != "DRAFT":
                return JsonResponse({"error": "ยกเลิกได้เฉพาะ Draft"}, status=409)
            run.status = "CANCELLED"
            run.save(update_fields=["status"])
        else:
            return JsonResponse({"error": "action ต้องเป็น publish หรือ cancel"}, status=400)
    return JsonResponse({"run": _run_summary(run)})


@require_role("staff", api=True)
@require_GET
def taxonomy_run_detail(request, run_id):
    run = get_object_or_404(TaxonomyRun, id=run_id)
    return JsonResponse({
        "input_count": run.source_incident_count,
        "prompt": run.prompt,
        "run": _run_summary(run),
        "has_published": TaxonomyRun.objects.filter(status="PUBLISHED").exclude(id=run.id).exists(),
        "result": normalize_taxonomy(run.raw_response),
        "raw_result": run.raw_response,
    })
