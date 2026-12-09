import json
import os
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID

import requests
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_POST

from ..access import require_role
from ..access_reports import record_access_report
from ..models import Conversation, Incident, Message
from .agent import resource_fields, run_agent
from .line import handle_line_webhook
from .recommendations import GUIDANCE, TOOL_DESCRIPTIONS, LocalRecommendations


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


@never_cache
@require_role("citizen", api=True)
@require_POST
def voice_token(request):
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        return JsonResponse({"error": "ระบบยังไม่ได้ตั้งค่าการโทร"}, status=503)

    model = os.getenv("GEMINI_LIVE_MODEL") or "gemini-4-live"
    voice = os.getenv("GEMINI_LIVE_VOICE") or "Leda"
    setup = {
        "model": f"models/{model.removeprefix('models/')}",
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "systemInstruction": {"parts": [{"text": (
            "คุณคือผู้ช่วย AI รับแจ้งเหตุของ Citizen Agent พูดภาษาไทยที่เป็นธรรมชาติ "
            "เหมือนเจ้าหน้าที่คอลเซ็นเตอร์ที่ตั้งใจฟัง น้ำเสียงอบอุ่น สงบ ชัดเจน และเป็นมืออาชีพ "
            "เรียกผู้แจ้งว่า ‘คุณ’ ใช้ ‘ค่ะ’ กับประโยคบอกเล่า และ ‘คะ’ กับคำถามตามธรรมชาติ "
            "หลีกเลี่ยงคำสั่งห้วน ๆ คำแซว การตำหนิ และการเร่งผู้แจ้ง "
            "เปิดสายครั้งเดียวว่า ‘สวัสดีค่ะ ดิฉันเป็นผู้ช่วย AI รับแจ้งเหตุของ Citizen Agent ค่ะ’ "
            "แล้วถามเรื่องที่ยังขาด เช่น ‘ขอทราบว่าเกิดเหตุอะไรขึ้นคะ’ "
            "เมื่อผู้แจ้งเล่าเหตุ ให้รับฟังและตอบรับอย่างเหมาะสมก่อนถามต่อ เช่น ‘รับทราบค่ะ ขอทราบจุดที่เกิดเหตุได้ไหมคะ’ "
            "ถามทีละเรื่องแล้วรอคำตอบ ใช้ข้อมูลที่มีแล้วโดยไม่ถามซ้ำ "
            "หลังทราบรายละเอียดเหตุ ถ้าผู้ใช้ยังไม่มีหมุดให้เรียก request_incident_location "
            "ถ้าได้ requested ให้บอกว่ากดปุ่มเลือกจุดเกิดเหตุใต้ข้อความในแชตได้ "
            "ถ้าได้ pin_available ให้ใช้หมุดที่มีและไม่ขอปักซ้ำ "
            "เก็บรายละเอียดเหตุ ผู้บาดเจ็บหรือกลุ่มเปราะบาง จุดเกิดเหตุหรือจุดสังเกต "
            "เบอร์ติดต่อ และความช่วยเหลือที่ต้องการ อย่าเดาข้อมูล "
            "อ่านทวนที่อยู่และอ่านเบอร์โทรทีละตัวด้วยจังหวะที่ฟังทัน เช่น "
            "‘ขออนุญาตทวนข้อมูลนะคะ หากมีส่วนไหนคลาดเคลื่อน แจ้งแก้ไขได้เลยค่ะ’ "
            "จากนั้นใช้ review_incident แสดงร่าง แล้วบอกให้ผู้ใช้ตรวจและกดยืนยันบนหน้าจอ "
            "อย่าบอกว่าบันทึกเคส ส่งเจ้าหน้าที่ หรือกำลังมีคนไปช่วย "
            "ใช้ข้อความประวัติเป็นข้อมูลประกอบการสนทนา "
            "เมื่อผู้ใช้ถามระดับน้ำให้เรียก nearby_water_levels เมื่อถามหาศูนย์ให้เรียก nearby_shelters "
            "เมื่อผู้ใช้ถามว่าควรเดินทางไปศูนย์หรือไปทางไหน ให้เรียกทั้งสาม tools ก่อนให้คำแนะนำ "
            + GUIDANCE
        )}]},
        "tools": [{"functionDeclarations": [{
            "name": "request_incident_location",
            "description": "ตรวจว่ามีหมุดจุดเกิดเหตุแล้วหรือไม่ เปิดตัวเลือกบนหน้าจอเฉพาะกรณียังไม่มีหมุด",
        }, {
            "name": "review_incident",
            "description": "แสดงร่างเหตุให้ผู้ใช้ตรวจและยืนยันบนหน้าจอ",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "summary": {"type": "STRING", "description": "รายละเอียดเหตุ จุดเกิดเหตุ เบอร์ติดต่อ และความช่วยเหลือที่ขอ"},
                },
                "required": ["summary"],
            },
        }] + [
            {"name": name, "description": description}
            for name, description in TOOL_DESCRIPTIONS.items()
        ]}],
    }
    now = timezone.now()
    try:
        response = requests.post(
            "https://generativelanguage.googleapis.com/v1beta/auth_tokens",
            headers={"x-goog-api-key": api_key},
            json={
                "uses": 1,
                "expireTime": (now + timedelta(minutes=10)).isoformat(),
                "newSessionExpireTime": (now + timedelta(minutes=1)).isoformat(),
                "bidiGenerateContentSetup": setup,
            },
            timeout=10,
        )
        response.raise_for_status()
        token = response.json()["name"]
    except (requests.RequestException, ValueError, KeyError):
        return JsonResponse({"error": "เปิดสายไม่ได้ กรุณาลองอีกครั้งหรือพิมพ์ในแชต"}, status=502)
    return JsonResponse({"token": token, "setup": setup})


@require_role("citizen", api=True)
@require_POST
def recommendation_tool(request):
    try:
        data = json.loads(request.body)
        name = data["tool"]
        if name not in TOOL_DESCRIPTIONS:
            raise ValueError("Unknown tool")
        recommendations = LocalRecommendations(data["latitude"], data["longitude"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return JsonResponse({"error": "ต้องใช้ชื่อเครื่องมือและพิกัดปัจจุบันที่ถูกต้อง"}, status=400)
    return JsonResponse(getattr(recommendations, name)())


@require_role("citizen", api=True)
@require_POST
def chat_api(request):
    try:
        data = json.loads(request.body)
        message = str(data["message"]).strip()
        if not message:
            raise ValueError("Empty message")
        if "latitude" not in data and "longitude" not in data:
            return JsonResponse({
                "action": "choose_location",
                "reply": "ขอหมุดจุดเกิดเหตุด้วยค่ะ เลือกบนแผนที่หรือใช้ตำแหน่งปัจจุบันได้",
            })
        lat, lon = Decimal(str(data["latitude"])), Decimal(str(data["longitude"]))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("Invalid message or coordinates")
    except (KeyError, TypeError, ValueError, InvalidOperation, json.JSONDecodeError):
        return JsonResponse({"error": "กรุณาส่งข้อความและพิกัด latitude/longitude ที่ถูกต้อง"}, status=400)

    location_hint = data.get("location_hint")
    location_hint = location_hint.strip()[:300] if isinstance(location_hint, str) else ""
    pin_source = {"location_source": "หมุดจุดเกิดเหตุที่ผู้ใช้เลือกบนหน้าแชต"} if data.get("incident_pin") is True else {}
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
            message=message, lat=float(lat), lon=float(lon), **pin_source,
        )
    except Exception as exc:
        return JsonResponse({"error": f"Agent error: {exc}"}, status=502)

    reply = str(result.agent_reply)
    Message.objects.create(conversation=conversation, role="assistant", content=reply)
    if not result.reports_incident and data.get("confirmed_voice_incident") is not True:
        return JsonResponse({
            "conversation_id": str(conversation.id), "incident_id": None, "reply": reply,
            "priority": None, "problem": "", "vulnerable_people": [],
        })
    location = location_hint or result.location
    incident, _ = Incident.objects.update_or_create(
        conversation=conversation,
        defaults={
            "latitude": lat, "longitude": lon,
            **({"location": location} if location else {}), "problem": result.problem,
            "vulnerable_people": list(result.vulnerable_people),
            "priority": result.priority,
            **resource_fields(result),
            "is_same_as_login_location": result.is_same_as_login_location,
        },
    )
    access_check = record_access_report(incident, message)
    return JsonResponse({
        "access_check": access_check,
        "conversation_id": str(conversation.id), "incident_id": incident.id,
        "reply": reply, "priority": result.priority, "problem": result.problem,
        "vulnerable_people": list(result.vulnerable_people),
    })
