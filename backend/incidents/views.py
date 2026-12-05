import csv
import io
import json
import os
from decimal import Decimal, InvalidOperation

import requests
from django.db import transaction
from django.db.models import Max
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from .agent import run_agent
from .allocation import build_proposal
from .line import handle_line_webhook
from .models import Conversation, Incident, IncidentClassification, Message, Resource, TaxonomyCategory, TaxonomyRun
from .resource_agents.v1 import build_area_plan as build_v1_plan
from .resource_agents.v2 import build_area_plan as build_v2_plan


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


@ensure_csrf_cookie
def chat_page(request):
    return render(request, "incidents/chat.html")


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
    for resource in Resource.objects.filter(province__in=provinces, quantity__gt=0):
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
    api_url = os.getenv("TAXONOMY_API_URL", "https://unstagy-partingly-leola.ngrok-free.dev/v1/taxonomy")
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


@csrf_exempt
@require_POST
def line_webhook(request):
    return handle_line_webhook(request)


def allocation_proposal_api(request, incident_id):
    try:
        proposal = build_proposal(incident_id)
    except Incident.DoesNotExist:
        return JsonResponse({"error": "ไม่พบเหตุการณ์ที่เลือก"}, status=404)
    return JsonResponse(proposal.model_dump())


@require_POST
def area_allocation_plan_api(request):
    try:
        payload = json.loads(request.body or "{}")
        incident_ids = list(dict.fromkeys(int(value) for value in payload.get("incident_ids", [])))
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse({"error": "incident_ids ต้องเป็นรายการตัวเลข"}, status=400)
    if not incident_ids or len(incident_ids) > 500:
        return JsonResponse({"error": "กรุณาเลือกเหตุการณ์ 1–500 รายการ"}, status=400)
    incidents = list(Incident.objects.filter(id__in=incident_ids))
    if not incidents:
        return JsonResponse({"error": "ไม่พบเหตุการณ์ในขอบเขตที่เลือก"}, status=404)
    scope = payload.get("scope") if isinstance(payload.get("scope"), dict) else {}
    plan = build_v1_plan(incidents, scope={
        "level": str(scope.get("level") or "selection")[:30],
        "value": str(scope.get("value") or "เหตุที่ผ่านตัวกรอง")[:200],
    })
    return JsonResponse(plan.model_dump())


@require_POST
def area_allocation_plan_v2_api(request):
    try:
        payload = json.loads(request.body or "{}")
        incident_ids = list(dict.fromkeys(int(value) for value in payload.get("incident_ids", [])))
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse({"error": "incident_ids ต้องเป็นรายการตัวเลข"}, status=400)
    if not incident_ids or len(incident_ids) > 100:
        return JsonResponse({"error": "Resource Agent v2 รองรับเหตุการณ์ 1–100 รายการต่อร่าง"}, status=400)
    incidents = list(Incident.objects.filter(id__in=incident_ids))
    if not incidents:
        return JsonResponse({"error": "ไม่พบเหตุการณ์ในขอบเขตที่เลือก"}, status=404)
    scope = payload.get("scope") if isinstance(payload.get("scope"), dict) else {}
    plan = build_v2_plan(incidents, scope={
        "level": str(scope.get("level") or "selection")[:30],
        "value": str(scope.get("value") or "เหตุที่ผ่านตัวกรอง")[:200],
    })
    return JsonResponse(plan.model_dump())


@require_POST
def chat_api(request):
    try:
        data = json.loads(request.body)
        message = str(data["message"]).strip()
        lat, lon = Decimal(str(data["latitude"])), Decimal(str(data["longitude"]))
        if not message or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("Invalid message or coordinates")
    except (KeyError, TypeError, ValueError, InvalidOperation, json.JSONDecodeError):
        return JsonResponse({"error": "กรุณาส่งข้อความและพิกัด latitude/longitude ที่ถูกต้อง"}, status=400)

    conversation = None
    conversation_id = data.get("conversation_id")
    if conversation_id:
        conversation = Conversation.objects.filter(id=conversation_id).first()
    if conversation is None:
        conversation = Conversation.objects.create()

    previous = list(conversation.messages.all())
    history = "\n".join(f"{m.role}: {m.content}" for m in previous[-20:])
    Message.objects.create(conversation=conversation, role="user", content=message)

    try:
        result = run_agent(
            current_time=timezone.localtime().isoformat(), history=history,
            message=message, lat=float(lat), lon=float(lon),
        )
    except Exception as exc:
        return JsonResponse({"error": f"Agent error: {exc}"}, status=502)

    reply = str(result.agent_reply)
    Message.objects.create(conversation=conversation, role="assistant", content=reply)
    incident, _ = Incident.objects.update_or_create(
        conversation=conversation,
        defaults={
            "latitude": lat, "longitude": lon,
            "location": result.location or "", "problem": result.problem,
            "vulnerable_people": list(result.vulnerable_people),
            "priority": result.priority,
            "is_same_as_login_location": result.is_same_as_login_location,
        },
    )
    return JsonResponse({
        "conversation_id": str(conversation.id), "incident_id": incident.id,
        "reply": reply, "priority": result.priority, "problem": result.problem,
        "vulnerable_people": list(result.vulnerable_people),
    })
