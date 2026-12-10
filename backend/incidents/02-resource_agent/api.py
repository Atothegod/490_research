import json

from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST, require_safe

from ..access import require_role
from ..access_reports import plan_access_alerts
from ..models import Incident, ResourcePlanDraft
from .allocation import build_proposal
from .v1 import build_area_plan as build_v1_plan
from .v2 import build_area_plan as build_v2_plan


@require_role("staff", api=True)
def allocation_proposal_api(request, incident_id):
    if Incident.objects.filter(pk=incident_id, latitude__isnull=True).exists() or Incident.objects.filter(
        pk=incident_id, longitude__isnull=True,
    ).exists():
        return JsonResponse({"error": "เคสนี้ยังไม่มีพิกัดจุดเกิดเหตุ"}, status=400)
    try:
        proposal = build_proposal(incident_id)
    except Incident.DoesNotExist:
        return JsonResponse({"error": "ไม่พบเหตุการณ์ที่เลือก"}, status=404)
    return JsonResponse(proposal.model_dump())


@require_role("staff", api=True)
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
    if any(row.latitude is None or row.longitude is None for row in incidents):
        return JsonResponse({"error": "บางเคสยังไม่มีพิกัดจุดเกิดเหตุ กรุณาเลือกเคสที่มีพิกัด"}, status=400)
    scope = payload.get("scope") if isinstance(payload.get("scope"), dict) else {}
    plan = build_v1_plan(incidents, scope={
        "level": str(scope.get("level") or "selection")[:30],
        "value": str(scope.get("value") or "เหตุที่ผ่านตัวกรอง")[:200],
    })
    return JsonResponse(plan.model_dump())


@require_role("staff", api=True)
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
    if any(row.latitude is None or row.longitude is None for row in incidents):
        return JsonResponse({"error": "บางเคสยังไม่มีพิกัดจุดเกิดเหตุ กรุณาเลือกเคสที่มีพิกัด"}, status=400)
    scope = payload.get("scope") if isinstance(payload.get("scope"), dict) else {}
    plan = build_v2_plan(incidents, scope={
        "level": str(scope.get("level") or "selection")[:30],
        "value": str(scope.get("value") or "เหตุที่ผ่านตัวกรอง")[:200],
    })
    document = plan.model_dump(mode="json")
    draft = ResourcePlanDraft.objects.create(payload=document)
    return JsonResponse({
        **document,
        "draft_id": draft.pk,
        "draft_url": reverse("resource_plan_document", args=[draft.pk]),
    })


@require_role("staff")
@require_safe
def resource_plan_documents(request):
    drafts = ResourcePlanDraft.objects.filter(province="").order_by("-pk")[:50]
    return render(request, "incidents/resource_plan.html", {"drafts": drafts})


@require_role("staff")
@require_safe
def resource_plan_document(request, draft_id):
    draft = get_object_or_404(ResourcePlanDraft, pk=draft_id, province="")
    return render(request, "incidents/resource_plan.html", {
        "draft": draft, "plan": draft.payload, "access_alerts": plan_access_alerts(draft),
    })


@require_role("staff")
@require_POST
def resource_plan_status(request, draft_id):
    draft = get_object_or_404(ResourcePlanDraft, pk=draft_id, province="")
    status = ResourcePlanDraft.Status
    transitions = {"approve": (status.DRAFT, status.APPROVED), "close": (status.APPROVED, status.CLOSED)}
    transition = transitions.get(request.POST.get("action"))
    if transition is None:
        return JsonResponse({"error": "ไม่รู้จักการเปลี่ยนสถานะแผน"}, status=400)
    previous, next_status = transition
    changed = ResourcePlanDraft.objects.filter(pk=draft.pk, status=previous).update(status=next_status)
    if not changed and not ResourcePlanDraft.objects.filter(pk=draft.pk, status=next_status).exists():
        return JsonResponse({"error": "สถานะแผนเปลี่ยนแล้ว กรุณาเปิดเอกสารอีกครั้ง"}, status=409)
    return redirect("resource_plan_document", draft_id=draft.pk)
