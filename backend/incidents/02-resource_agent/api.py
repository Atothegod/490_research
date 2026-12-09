import json

from django.http import JsonResponse
from django.views.decorators.http import require_POST

from ..access import require_role
from ..models import Incident
from .allocation import build_proposal
from .v1 import build_area_plan as build_v1_plan
from .v2 import build_area_plan as build_v2_plan


@require_role("staff", api=True)
def allocation_proposal_api(request, incident_id):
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
    scope = payload.get("scope") if isinstance(payload.get("scope"), dict) else {}
    plan = build_v2_plan(incidents, scope={
        "level": str(scope.get("level") or "selection")[:30],
        "value": str(scope.get("value") or "เหตุที่ผ่านตัวกรอง")[:200],
    })
    return JsonResponse(plan.model_dump())
