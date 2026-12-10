import csv
import io
import json
import os
from pathlib import Path

import requests
import mimetypes
from django.db import transaction
from django.db.models import Max
from django.http import FileResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from .models import Incident, IncidentClassification, Resource, Shelter, TaxonomyCategory, TaxonomyRun

mimetypes.add_type("image/svg+xml", ".svg", True)


TAXONOMY_COLORS = ["#e84a5f", "#f39c35", "#f1c40f", "#73d055", "#20bf6b", "#25b7c7", "#3498db", "#5267df", "#8e5bd9", "#d63cc4"]


def _run_summary(run):
    return {
        "id": run.id,
        "version": run.version,
        "status": run.status,
        "prompt": run.prompt,
        "model_name": run.model_name,
        "source_incident_count": run.source_incident_count,
        "category_count": run.categories.count(),
        "created_at": timezone.localtime(run.created_at).isoformat(),
        "published_at": timezone.localtime(run.published_at).isoformat() if run.published_at else None,
    }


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
    logo_svg = (Path(__file__).resolve().parent / "static" / "incidents" / "natee-thinking.svg").read_text()
    return render(request, "incidents/shelters.html", {"shelters": shelters, "shelter_logo_svg": mark_safe(logo_svg)})


@require_GET
def shelter_logo(request):
    base = Path(__file__).resolve().parent / "static" / "incidents"
    if request.path.endswith(".png"):
        return FileResponse((base / "line-oa-profile-noring.png").open("rb"), content_type="image/png")
    return FileResponse((base / "natee-thinking.svg").open("rb"), content_type="image/svg+xml")


def dashboard(request):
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
    incidents = [{
        "id": row.id,
        "lat": float(row.latitude),
        "lon": float(row.longitude),
        "priority": row.priority,
        "tambon": row.tambon,
        "amphoe": row.amphoe,
        "province": row.province,
        "location": row.location,
        "problem": row.problem,
        "taxonomy": classifications.get(row.id),
        "updated_at": timezone.localtime(row.updated_at).isoformat(),
    } for row in Incident.objects.all()]
    categories = list(published.categories.values("id", "name", "color")) if published else []
    center_map = {}
    provinces = {row["province"] for row in incidents}
    for resource in Resource.mapped_available().filter(province__in=provinces):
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
    return render(request, "incidents/dashboard.html", {
        "incidents": incidents, "resource_centers": resource_centers,
        "published_run": published, "taxonomy_categories": categories, "preview_mode": preview_mode,
    })


@ensure_csrf_cookie
def taxonomy_page(request):
    incident_rows = [{"case_id": row.id, "area": f"ต.{row.tambon} อ.{row.amphoe} จ.{row.province}", "priority": row.priority, "problem": row.problem} for row in Incident.objects.all()]
    runs = [_run_summary(run) for run in TaxonomyRun.objects.prefetch_related("categories")[:20]]
    published = next((run for run in runs if run["status"] == "PUBLISHED"), None)
    return render(request, "incidents/taxonomy.html", {"incident_rows": incident_rows, "taxonomy_runs": runs, "published_run": published})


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
    prompt = str(payload.get("prompt") or "จัดกลุ่มตามประเภทปัญหาและความเร่งด่วน โดยค้นหาจำนวนกลุ่มเอง").strip()
    incidents = list(Incident.objects.all())
    if not incidents:
        return JsonResponse({"error": "ไม่มีข้อมูล Incident สำหรับจัดกลุ่ม"}, status=400)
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
    taxonomy = result.get("taxonomy") or {}
    clusters = taxonomy.get("clusters") or []
    assignments = result.get("assignments") or []
    incident_by_id = {str(row.id): row for row in incidents}
    with transaction.atomic():
        version = (TaxonomyRun.objects.aggregate(value=Max("version"))["value"] or 0) + 1
        run = TaxonomyRun.objects.create(
            version=version,
            prompt=prompt,
            model_name=str((result.get("metadata") or {}).get("gemini_model") or ""),
            source_incident_count=len(incidents),
            metadata=result.get("metadata") or {},
            raw_response=result,
        )
        category_map = {}
        for index, cluster in enumerate(clusters):
            external_id = str(cluster.get("cluster_id", index))
            category_map[external_id] = TaxonomyCategory.objects.create(
                run=run,
                external_cluster_id=external_id,
                name=str(cluster.get("name_th") or cluster.get("name") or f"กลุ่ม {index + 1}"),
                description=str(cluster.get("description_th") or cluster.get("description") or ""),
                color=TAXONOMY_COLORS[index % len(TAXONOMY_COLORS)],
            )
        for item in assignments:
            incident = incident_by_id.get(str(item.get("id", item.get("case_id"))))
            category = category_map.get(str(item.get("cluster_id")))
            if not incident or not category:
                continue
            IncidentClassification.objects.create(
                run=run,
                incident=incident,
                category=category,
                confidence=item.get("confidence"),
                x=item.get("x"),
                y=item.get("y"),
                source_text=str(item.get("content", item.get("problem")) or ""),
            )
    return JsonResponse({"input_count": len(incidents), "prompt": prompt, "run": _run_summary(run), "has_published": TaxonomyRun.objects.filter(status="PUBLISHED").exists(), "result": result})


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


@require_GET
def taxonomy_run_detail(request, run_id):
    run = get_object_or_404(TaxonomyRun, id=run_id)
    return JsonResponse({
        "input_count": run.source_incident_count,
        "prompt": run.prompt,
        "run": _run_summary(run),
        "has_published": TaxonomyRun.objects.filter(status="PUBLISHED").exclude(id=run.id).exists(),
        "result": run.raw_response,
    })
