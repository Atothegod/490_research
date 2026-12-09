import json
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_POST

from ..access import require_role
from ..models import Conversation, Incident, Message
from .agent import resource_fields, run_agent
from .line import handle_line_webhook


@require_role("citizen")
@ensure_csrf_cookie
def chat_page(request):
    return render(request, "incidents/chat.html", {
        "citizen_session_id": request.session["citizen_session_id"],
    })


@csrf_exempt
@require_POST
def line_webhook(request):
    return handle_line_webhook(request)


@require_role("citizen", api=True)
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

    citizen_session_id = request.session["citizen_session_id"]
    conversation_id = data.get("conversation_id")
    if conversation_id is not None:
        try:
            conversation_id = UUID(str(conversation_id))
        except ValueError:
            return JsonResponse({"error": "รหัสการสนทนาไม่ถูกต้อง"}, status=400)
        conversation = Conversation.objects.filter(
            id=conversation_id,
            channel=Conversation.Channel.WEB,
            citizen_session_id=citizen_session_id,
        ).first()
        if conversation is None:
            return JsonResponse({"error": "ไม่พบการสนทนาในเซสชันนี้"}, status=404)
    else:
        conversation = Conversation.objects.create(
            channel=Conversation.Channel.WEB,
            citizen_session_id=citizen_session_id,
        )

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
            **resource_fields(result),
            "is_same_as_login_location": result.is_same_as_login_location,
        },
    )
    return JsonResponse({
        "conversation_id": str(conversation.id), "incident_id": incident.id,
        "reply": reply, "priority": result.priority, "problem": result.problem,
        "vulnerable_people": list(result.vulnerable_people),
    })
