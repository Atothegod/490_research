import json
import logging
import os
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID

import requests
from django.db import transaction
from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_POST

from ..access import require_role
from ..access_reports import record_access_report
from ..admin_geography import incident_area
from ..case_ids import case_report_summary, ensure_case_reference, find_owned_case
from ..models import Conversation, Incident, LineSession, Message
from .agent import (
    DisasterAgentSignature,
    STAFF_CONTACT_GUIDANCE,
    execute_location_tools,
    plan_location_tools,
    public_tool_activity,
    intake_case_reference,
    landmark_update,
    intake_fields,
    intake_history,
    reported_text,
    run_agent,
)
from .line import handle_line_webhook
from .line_call import SESSION_THREAD, citizen_conversation, citizen_scope
from .answer_checks import CHECK_LABELS, summarize_check
from .recommendations import (
    GUIDANCE,
    TOOL_DESCRIPTIONS,
    LocalRecommendations,
    coordinates,
)


logger = logging.getLogger(__name__)


@never_cache
@ensure_csrf_cookie
def chat_page(request):
    linked_thread = request.session.get(SESSION_THREAD)
    if request.headers.get("X-Citizen-Line-Gateway") == "1" and not linked_thread:
        return redirect("line_call_entry")
    if request.session.get("portal_role") != "citizen" or not request.session.get("citizen_session_id"):
        return redirect("citizen_login")
    context = {"citizen_session_id": request.session["citizen_session_id"]}
    if linked_thread:
        thread = Conversation.objects.filter(pk=linked_thread, channel=Conversation.Channel.LINE).first()
        if not thread:
            return redirect("line_call_entry")
        case = getattr(thread, "incident", None)
        location = getattr(thread, "line_session", None) or case
        pin = None
        if location and location.latitude is not None and location.longitude is not None:
            pin = {"latitude": float(location.latitude), "longitude": float(location.longitude),
                   "landmark": getattr(location, "location_label", "") or ""}
        context["line_thread"] = {
            "id": str(thread.pk), "title": "โทรหานทีจาก LINE", "conversationId": str(thread.pk),
            "pin": pin, "humanHandled": bool(thread.handled_by_id),
            "lastStaffMessage": thread.messages.filter(role="staff").order_by("-pk")
            .values_list("pk", flat=True).first() or 0,
            "messages": [{"role": item.role, "content": item.content}
                         for item in reversed(list(thread.messages.order_by("-pk")[:30]))],
        }
        if case:
            context["line_thread"]["incident"] = {
                "id": case.pk, "case_reference": case.external_incident_id,
                "status": case.get_status_display(), "priority": case.priority,
            }
    return render(request, "incidents/chat.html", context)


@csrf_exempt
@require_POST
def line_webhook(request):
    return handle_line_webhook(request)


@never_cache
@require_role("citizen", api=True)
@require_POST
def voice_token(request):
    try:
        conversation_id = json.loads(request.body or "{}").get("conversation_id")
        conversation_id = UUID(conversation_id) if conversation_id else None
    except (ValueError, TypeError, AttributeError):
        return JsonResponse({"error": "รหัสการสนทนาไม่ถูกต้อง"}, status=400)
    scope = Conversation.objects.filter(**citizen_scope(request))
    if conversation_id:
        scope = scope.filter(pk=conversation_id)
    if (conversation_id or request.session.get(SESSION_THREAD)) and not scope.exists():
        return JsonResponse({"error": "ไม่พบบทสนทนา"}, status=404)
    if (conversation_id or request.session.get(SESSION_THREAD)) and scope.filter(handled_by__isnull=False).exists():
        return JsonResponse({"error": "เจ้าหน้าที่กำลังดูแลบทสนทนานี้"}, status=409)
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        return JsonResponse({"error": "ระบบยังไม่ได้ตั้งค่าการโทร"}, status=503)

    model = os.getenv("GEMINI_LIVE_MODEL") or "gemini-4-live"
    voice = os.getenv("GEMINI_LIVE_VOICE") or "Leda"
    setup = {
        "model": f"models/{model.removeprefix('models/')}",
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}
            },
        },
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "realtimeInputConfig": {"activityHandling": "NO_INTERRUPTION"},
        "systemInstruction": {
            "parts": [
                {
                    "text": (
                        DisasterAgentSignature.__doc__ + "\n"
                        "พูดภาษาไทยที่เป็นธรรมชาติ "
                        "เหมือนเจ้าหน้าที่คอลเซ็นเตอร์ที่ตั้งใจฟัง น้ำเสียงอบอุ่น สงบ ชัดเจน และเป็นมืออาชีพ "
                        "เรียกผู้แจ้งว่า ‘คุณ’ ใช้ ‘ค่ะ’ กับประโยคบอกเล่า และ ‘คะ’ กับคำถามตามธรรมชาติ "
                        "หลีกเลี่ยงคำสั่งห้วน ๆ คำแซว การตำหนิ และการเร่งผู้แจ้ง "
                        "เปิดสายครั้งเดียวว่า ‘สวัสดีค่ะ นทีเป็นผู้ช่วยรับแจ้งเหตุค่ะ’ "
                        "แล้วถามเรื่องที่ยังขาด เช่น ‘ขอทราบว่าเกิดเหตุอะไรขึ้นคะ’ "
                        "ถามว่าเกิดอะไรขึ้นและต้องการความช่วยเหลืออะไรก่อนถามตำแหน่ง "
                        "หากผู้แจ้งเล่าคนละเหตุกับเคสที่บันทึกแล้ว ให้แนะนำให้กดแชตใหม่เพื่อแยกเคส "
                        "ถามว่ามีเด็กเล็ก ผู้สูงอายุ ผู้พิการ ผู้ป่วยติดเตียง หรือผู้บาดเจ็บหรือไม่ หากยังไม่ทราบ ให้รอคำตอบก่อนสรุปร่าง คำตอบว่าไม่มีถือว่าครบแล้ว "
                        "ถามทีละเรื่องแล้วรอคำตอบ ใช้ข้อมูลที่มีแล้วโดยไม่ถามซ้ำ ถ้าเพิ่งถามคำถาม ให้รอคำตอบก่อนเปิดร่าง "
                        "ถ้าเป็นเหตุเร่งด่วน ต้องการกู้ภัย หรือถามหาศูนย์พักพิงและยังไม่มีหมุด ให้เรียก request_incident_location "
                        "โดยส่ง use_current_location=false และเรียกก่อนเริ่มพูด เพื่อเปิดปุ่มใช้ตำแหน่งปัจจุบันและปักหมุด แล้วค่อยตอบให้จบในครั้งเดียว "
                        "สำหรับเหตุทั่วไป หลังทราบรายละเอียดเหตุ ถ้ายังไม่มีหมุด ให้ถามว่าตอนนี้อยู่ตรงจุดเกิดเหตุและให้ใช้ตำแหน่งเครื่องปักหมุดได้ไหม แล้วรอคำตอบ "
                        "เรียก request_incident_location โดยส่ง use_current_location=true เฉพาะเมื่อผู้แจ้งยืนยันทั้งสองอย่าง "
                        "ถ้าอยู่คนละที่หรือไม่ให้ใช้ GPS ให้ส่ง use_current_location=false เพื่อให้เลือกหมุดเอง "
                        "ถ้าได้ pin_saved หน้าจอแสดงผลแล้ว ให้ถามเพียงข้อมูลรับแจ้งที่จำเป็นถ้ายังขาด ห้ามทวนหมุดหรือแนะนำศูนย์เอง "
                        "ถ้าได้ requested หน้าจอแสดงปุ่มส่งตำแหน่งแล้ว ให้บอกขั้นตอนถัดไปสั้น ๆ เพียงครั้งเดียว ถ้ามีอันตรายให้พูดคำแนะนำฉุกเฉินให้จบก่อน แล้วรอหมุด "
                        "ถามเรื่องอื่นในรอบถัดไปเมื่อผู้ใช้ตอบหรือส่งหมุดแล้ว "
                        "ถ้าได้ already_requested ให้รอผู้ใช้ส่งหมุดโดยไม่พูดขอซ้ำ หากเริ่มพูดคำแนะนำฉุกเฉินแล้วให้พูดประโยคนั้นให้จบ "
                        "ก่อนพูดว่าไม่มีพิกัดในคำถามเรื่องศูนย์พักพิงหรือระดับน้ำ ให้เรียกเครื่องมือค้นที่ตรงกับคำถามก่อน "
                        "เครื่องมือจะใช้หมุดล่าสุดในหน้าจอเอง แม้ตอนเริ่มสายจะยังไม่มีหมุด "
                        "ขอพิกัดเพิ่มเฉพาะเมื่อเครื่องมือคืน location_unavailable "
                        "ถ้าได้ pin_available ให้ใช้หมุดที่มีและไม่ขอปักซ้ำ "
                        "หลังมีหมุด ให้ถามชื่อสถานที่หรือจุดสังเกตถ้ายังไม่ได้ระบุ เช่น อาคาร ชั้น หรือซอย "
                        "เก็บรายละเอียดเหตุ ผู้บาดเจ็บหรือกลุ่มเปราะบาง จุดเกิดเหตุหรือจุดสังเกต "
                        "เบอร์ติดต่อ และความช่วยเหลือที่ต้องการ อย่าเดาข้อมูล "
                        "ใช้ review_incident เมื่อข้อมูลพร้อมให้ตรวจ หรือผู้ใช้ขอดูร่าง หน้าจอจะแสดงร่างและปุ่มยืนยันเอง หลังเครื่องมือตอบให้จบรอบโดยไม่พูดซ้ำ "
                        "ถ้าร่างเปิดอยู่แล้วให้รอผู้ใช้ตรวจ อย่าอ่านทวนร่าง ที่อยู่ เบอร์โทร หรือเลขเคสระหว่างสาย เว้นแต่ผู้ใช้ขอโดยตรง "
                        "เมื่อระบบแจ้งว่าบันทึกสำเร็จ ให้พูดเลขรับแจ้งครั้งเดียวโดยใช้เลขจริงจากระบบ แชตแสดงรายละเอียดไว้แล้ว "
                        "การเปิดร่างหรือส่งหมุดยังไม่ยืนยันว่ามีคนรับเรื่อง กำลังดำเนินการ หรือประสานงาน "
                        "ห้ามใช้สำนวนเจ้าหน้าที่กำลังเร่งประสานงาน กำลังดำเนินการ หรือกำลังไปช่วยในสาย "
                        "ยืนยันเฉพาะการรับหมุดหรือการบันทึกเคสที่ระบบแจ้งว่าสำเร็จ "
                        "ถ้ามีเลขเคสแล้ว ให้ใช้ข้อมูลเคสนั้นต่อและตอบคำถามล่าสุดโดยตรง "
                        "ตอบสรุปเพียงครั้งเดียวหลังได้ผลเครื่องมือที่ต้องใช้ครบ "
                        "ถ้าผู้ใช้แค่ตอบรับหรือยังพูดไม่จบ ให้รอฟังต่อโดยไม่ถามนำหรือทวนคำตอบเดิม "
                        "ใช้ข้อความประวัติเป็นข้อมูลประกอบการสนทนา "
                        "ใช้หมุดของเหตุเดิมเมื่อผู้ใช้ถามข้อมูลพื้นที่ที่เกี่ยวข้อง การแจ้งว่ามีคนติดอยู่หรือขอกู้ภัยอย่างเดียวคือการรับแจ้งเหตุ ไม่ใช่การถามศูนย์พักพิงหรือระดับน้ำ "
                        "ถ้าผู้ใช้ถามต่อว่าควรทำอย่างไรหรือสถานการณ์เป็นอย่างไร ให้ดูบริบทภัยเดิม "
                        "และเรียกเครื่องมือพื้นที่ที่เกี่ยวข้องก่อนตอบ แม้ไม่ได้เอ่ยชื่อศูนย์หรือระดับน้ำโดยตรง "
                        "ค้นหรือแนะนำศูนย์พักพิงเฉพาะเมื่อผู้ใช้ถามเรื่องศูนย์ จุดปลอดภัย หรือทางเลือกอพยพที่เกี่ยวข้อง การขอให้มาช่วยคนติดอยู่ไม่ใช่การขอให้แนะนำจุดอพยพ "
                        "หากกำลังตรวจข้อมูล ให้บอกสั้น ๆ ว่ากำลังตรวจอะไร โดยไม่แสดง chain of thought ภายใน "
                        + GUIDANCE
                        + STAFF_CONTACT_GUIDANCE
                    )
                }
            ]
        },
        "tools": [
            {
                "functionDeclarations": [
                    {
                        "name": "request_incident_location",
                        "description": "ใช้หมุดที่มี อ่าน GPS เมื่อผู้แจ้งอนุญาต หรือเปิดตัวเลือกหมุดในแชต",
                        "parameters": {
                            "type": "OBJECT",
                            "properties": {
                                "use_current_location": {
                                    "type": "BOOLEAN",
                                    "description": "true เมื่อผู้แจ้งยืนยันว่าอยู่ตรงจุดเกิดเหตุและอนุญาตให้ใช้ GPS",
                                },
                            },
                        },
                    },
                    {
                        "name": "review_incident",
                        "description": "แสดงร่างเหตุให้ผู้ใช้ตรวจและยืนยันบนหน้าจอ",
                        "parameters": {
                            "type": "OBJECT",
                            "properties": {
                                "summary": {
                                    "type": "STRING",
                                    "description": "รายละเอียดเหตุ จุดเกิดเหตุ เบอร์ติดต่อ และความช่วยเหลือที่ขอ",
                                },
                            },
                            "required": ["summary"],
                        },
                    },
                ]
                + [
                    {"name": name, "description": description}
                    for name, description in TOOL_DESCRIPTIONS.items()
                ]
            }
        ],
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
    evidence = getattr(recommendations, name)()
    return JsonResponse({**evidence, "check": summarize_check(name, evidence)})


@require_role("citizen", api=True)
@require_POST
def voice_transcript(request):
    try:
        data = json.loads(request.body)
        role, content = data["role"], data["content"]
        if (
            role not in ("user", "assistant")
            or not isinstance(content, str)
            or not content.strip()
            or len(content) > 8000
        ):
            raise ValueError
        conversation_id = (
            UUID(data["conversation_id"]) if data.get("conversation_id") else None
        )
        voice_message_id = UUID(data["message_id"]) if data.get("message_id") else None
        pin = data.get("pin")
        lat, lon = (
            (float(pin["latitude"]), float(pin["longitude"])) if pin else (None, None)
        )
        if pin and not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return JsonResponse({"error": "ข้อมูลถอดเสียงไม่ถูกต้อง"}, status=400)

    saved_message = None
    if voice_message_id:
        scope = {f"conversation__{field}": value for field, value in citizen_scope(request).items()}
        saved_message = Message.objects.filter(voice_message_id=voice_message_id, **scope).select_related("conversation").first()
    if saved_message and conversation_id and saved_message.conversation_id != conversation_id:
        return JsonResponse({"error": "ไม่พบบทสนทนา"}, status=404)
    conversation = saved_message.conversation if saved_message else citizen_conversation(request, conversation_id)
    if not conversation:
        return JsonResponse({"error": "ไม่พบบทสนทนา"}, status=404)
    handled = bool(conversation.handled_by_id)
    should_save = not saved_message and (not handled or role == "user")
    previous = list(conversation.messages.order_by("-pk")[:20]) if should_save and role == "user" and not handled else []
    created = False
    if should_save:
        if voice_message_id:
            stored, created = Message.objects.get_or_create(voice_message_id=voice_message_id, defaults={
                "conversation": conversation, "role": role, "content": content,
            })
            if stored.conversation_id != conversation.pk:
                return JsonResponse({"error": "ไม่พบบทสนทนา"}, status=404)
        else:
            Message.objects.create(conversation=conversation, role=role, content=content)
            created = True
    if handled:
        return JsonResponse({"conversation_id": str(conversation.pk), "draft": conversation.voice_draft,
                             "human_handled": True})
    draft = conversation.voice_draft
    case = Incident.objects.filter(conversation=conversation).first()
    extraction_failed = False
    needs_vulnerability_followup = False
    if role == "user" and created:
        try:
            raw_report = reported_text(conversation)
            result = run_agent(
                current_time=timezone.localtime().isoformat(),
                history=intake_history(reversed(previous), raw_report, case),
                message=content,
                lat=lat,
                lon=lon,
                evidence={},
            )
            if (
                result.reports_incident
                and result.problem.strip()
                and not (case and getattr(result, "starts_new_incident", False))
            ):
                fields = intake_fields(result, case)
                needs_vulnerability_followup = getattr(result, "needs_vulnerability_followup", False)
                draft = {
                    **draft,
                    "problem": result.problem,
                    "priority": result.priority,
                    "vulnerable_people": list(result.vulnerable_people),
                    "location": result.location or draft.get("location", ""),
                    **fields,
                }
                if pin and result.is_same_as_login_location:
                    draft.update(latitude=lat, longitude=lon, **incident_area(lat, lon))
                elif pin:
                    draft.update(
                        latitude=None, longitude=None, tambon="", amphoe="", province=""
                    )
                location_fields = {
                    key: draft[key]
                    for key in (
                        "latitude",
                        "longitude",
                        "tambon",
                        "amphoe",
                        "province",
                    )
                    if key in draft
                }
                if "latitude" in location_fields:
                    location_fields["is_same_as_login_location"] = (
                        location_fields["latitude"] is not None
                    )
                with transaction.atomic():
                    Conversation.objects.select_for_update().get(pk=conversation.pk)
                    case, _ = Incident.objects.update_or_create(
                        conversation=conversation,
                        defaults={
                            "problem": draft["problem"],
                            "problem_desc": raw_report,
                            "priority": draft["priority"],
                            "location": draft["location"],
                            "vulnerable_people": draft["vulnerable_people"],
                            **fields,
                            **location_fields,
                        },
                    )
                    ensure_case_reference(case)
        except Exception:
            logger.warning(
                "Voice intake extraction failed for conversation %s", conversation.pk
            )
            extraction_failed = True
    if draft != conversation.voice_draft:
        conversation.voice_draft = draft
        conversation.save(update_fields=["voice_draft", "updated_at"])
    return JsonResponse(
        {
            "conversation_id": str(conversation.pk),
            "draft": draft,
            "case": {
                "id": case.pk,
                "case_reference": case.external_incident_id,
                "status": case.get_status_display(),
                "priority": case.priority,
            }
            if case
            else None,
            "extraction_failed": extraction_failed,
            "needs_vulnerability_followup": needs_vulnerability_followup and not extraction_failed,
        }
    )


@require_role("citizen", api=True)
@require_POST
def chat_api(request):
    received_at = timezone.now()
    try:
        data = json.loads(request.body)
        message = str(data["message"]).strip()
        if not message:
            raise ValueError("Empty message")
        if "latitude" not in data and "longitude" not in data:
            lat = lon = None
        else:
            lat, lon = Decimal(str(data["latitude"])), Decimal(str(data["longitude"]))
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError("Invalid message or coordinates")
    except (KeyError, TypeError, ValueError, InvalidOperation, json.JSONDecodeError):
        return JsonResponse(
            {"error": "กรุณาส่งข้อความ และถ้าส่งพิกัดต้องเป็น latitude/longitude ที่ถูกต้อง"},
            status=400,
        )

    user_pin = None
    user_location = data.get("user_location")
    if user_location is not None:
        try:
            user_pin = coordinates(
                user_location["latitude"], user_location["longitude"]
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            return JsonResponse({"error": "พิกัดปัจจุบันไม่ถูกต้อง"}, status=400)

    location_hint = data.get("location_hint")
    location_hint = (
        location_hint.strip()[:300] if isinstance(location_hint, str) else ""
    )
    pin_source = (
        {"location_source": "หมุดจุดเกิดเหตุที่ผู้ใช้เลือกบนหน้าแชต"}
        if data.get("incident_pin") is True
        else {}
    )
    conversation_id = data.get("conversation_id")
    update_pin = data.get("update_incident_pin") is True
    if update_pin and (conversation_id is None or lat is None or lon is None):
        return JsonResponse({"error": "กรุณาระบุการสนทนาที่ต้องการแก้ไขหมุด"}, status=400)
    if conversation_id is not None:
        try:
            conversation_id = UUID(str(conversation_id))
        except ValueError:
            return JsonResponse({"error": "รหัสการสนทนาไม่ถูกต้อง"}, status=400)
    conversation = citizen_conversation(request, conversation_id)
    if not conversation:
        return JsonResponse({"error": "ไม่พบการสนทนาในเซสชันนี้"}, status=404)

    pin_message = (
        f"จุดเกิดเหตุ: {location_hint or f'{lat:.5f}, {lon:.5f}'}"
        if lat is not None
        else ""
    )
    if update_pin:
        area = incident_area(lat, lon)
        with transaction.atomic():
            incident = (
                Incident.objects.select_for_update()
                .filter(conversation=conversation)
                .first()
            )
            if incident is None:
                return JsonResponse({"error": "ยังไม่มีเคสที่บันทึกไว้ในการสนทนานี้"}, status=404)
            incident.latitude = lat
            incident.longitude = lon
            incident.location = location_hint
            incident.is_same_as_login_location = True
            for field, value in area.items():
                setattr(incident, field, value)
            incident.save(
                update_fields=[
                    "latitude",
                    "longitude",
                    "location",
                    "is_same_as_login_location",
                    "updated_at",
                    *area,
                ]
            )
            if conversation.channel == Conversation.Channel.LINE:
                LineSession.objects.filter(conversation=conversation).update(
                    latitude=lat, longitude=lon, location_label=location_hint, updated_at=timezone.now(),
                )
            reply = "อัปเดตหมุดจุดเกิดเหตุแล้วค่ะ ถ้ามีรายละเอียดเพิ่มเติมแจ้งได้เลย"
            Message.objects.create(
                conversation=conversation, role="user", content=pin_message
            )
            Message.objects.create(
                conversation=conversation, role="assistant", content=reply
            )
        return JsonResponse({"reply": reply, "area": area})

    if data.get("confirmed_voice_incident") is True:
        Conversation.objects.filter(pk=conversation.pk, confirmed_at__isnull=True).update(confirmed_at=received_at)

    wants_stream = "application/x-ndjson" in request.headers.get("Accept", "")
    events = _chat_turn(
        conversation,
        message,
        lat,
        lon,
        location_hint,
        pin_message,
        pin_source,
        data,
        wants_stream,
        user_pin=user_pin,
    )
    if wants_stream:
        return StreamingHttpResponse(
            (json.dumps(event, ensure_ascii=False) + "\n" for event in events),
            content_type="application/x-ndjson; charset=utf-8",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
    event = next(events)
    if event["type"] == "error":
        return JsonResponse({"error": event["error"]}, status=502)
    return JsonResponse(event["data"])


def _staff_waiting(conversation):
    return {"type": "answer", "data": {
        "conversation_id": str(conversation.pk), "human_handled": True, "reply": "",
    }}


def _chat_turn(
    conversation,
    message,
    lat,
    lon,
    location_hint,
    pin_message,
    pin_source,
    data,
    stream,
    user_pin=None,
):
    previous = list(reversed(conversation.messages.order_by("-created_at", "-pk")[:20]))
    existing_case = getattr(conversation, "incident", None)
    confirmed = data.get("confirmed_voice_incident") is True
    shared_incident_pin = data.get("shared_incident_pin") is True
    history = "\n".join(f"{m.role}: {m.content}" for m in previous)
    saved_case = ""
    if existing_case:
        saved_case = (
            f"เคสที่บันทึกแล้ว {ensure_case_reference(existing_case)} "
            f"เหตุ: {existing_case.problem} จุดเกิดเหตุ: {existing_case.location}"
        )
        history = f"{saved_case}\n{history}"
        if (
            lat is None
            and existing_case.latitude is not None
            and existing_case.longitude is not None
        ):
            lat, lon = existing_case.latitude, existing_case.longitude
            pin_source = {"location_source": "พิกัดจุดเกิดเหตุจากเคสที่บันทึกแล้ว"}
    Message.objects.create(conversation=conversation, role="user", content=message)
    if shared_incident_pin:
        Message.objects.create(
            conversation=conversation, role="user", content=pin_message
        )

    if Conversation.objects.filter(pk=conversation.pk, handled_by__isnull=False).exists():
        yield _staff_waiting(conversation)
        return

    lookup_lat, lookup_lon = user_pin or (lat, lon)
    lookup_source = (
        {"location_source": "พิกัดปัจจุบันที่ผู้ใช้แชร์เพื่อค้นข้อมูลใกล้ตัว"} if user_pin else pin_source
    )
    answer_checks = []
    try:
        options = {}
        selected_tools = (
            plan_location_tools(history=history, message=message)
            if lookup_lat is not None and lookup_lon is not None and not confirmed and not shared_incident_pin
            else []
        )
        if stream:
            yield {"type": "composing", "label": public_tool_activity(selected_tools)}
        evidence = {}
        for tool in selected_tools:
            if stream:
                yield {
                    "type": "check_started",
                    "key": tool,
                    "label": CHECK_LABELS[tool],
                }
            evidence.update(execute_location_tools(lookup_lat, lookup_lon, [tool]))
            if stream:
                yield {
                    "type": "check_finished",
                    "key": tool,
                    **summarize_check(tool, evidence[tool]),
                }
        options["evidence"] = evidence
        if stream and selected_tools:
            yield {"type": "composing", "label": "นทีกำลังสรุปคำตอบจากข้อมูลที่ตรวจได้"}
        raw_report = reported_text(conversation)
        agent_history = intake_history(previous, raw_report, existing_case)
        if shared_incident_pin:
            agent_history += (
                "\nรอบนี้ผู้ใช้ส่งหมุดจุดเกิดเหตุเพื่อบันทึกข้อมูลรับแจ้ง "
                "ข้อความเดิมที่ส่งมาพร้อมหมุดเป็นบริบทของเหตุ ให้ตอบรับหมุดหรือถามข้อมูลรับแจ้งที่ยังขาดเท่านั้น "
                "ห้ามรายงานผลค้นพื้นที่ในรอบนี้"
            )
        result = run_agent(
            current_time=timezone.localtime().isoformat(),
            history=agent_history,
            message=message,
            lat=lookup_lat,
            lon=lookup_lon,
            answer_checks=answer_checks,
            **lookup_source,
            **options,
        )
    except Exception as exc:
        yield {"type": "error", "error": f"Agent error: {exc}"}
        return

    with transaction.atomic():
        locked = Conversation.objects.select_for_update().get(pk=conversation.pk)
        if locked.handled_by_id:
            events = [_staff_waiting(conversation)]
        else:
            events = list(_finish_chat_turn(
                conversation, existing_case, confirmed, message, lat, lon, location_hint,
                user_pin, lookup_lat, raw_report, result, answer_checks,
            ))
    if confirmed and conversation.channel == Conversation.Channel.LINE:
        from .inbox import _push_line

        for event in events:
            payload = event.get("data", {})
            if reference := payload.get("case_reference"):
                try:
                    _push_line(conversation, f"นทีบันทึกเหตุจากสายแล้วค่ะ เลขรับแจ้ง {reference}")
                except requests.RequestException:
                    logger.warning("LINE voice receipt not delivered for conversation %s", conversation.pk)
    yield from events


def _finish_chat_turn(conversation, existing_case, confirmed, message, lat, lon, location_hint,
                      user_pin, lookup_lat, raw_report, result, answer_checks):
    landmark = landmark_update(result, message, existing_case) if not confirmed and not user_pin else ""
    if landmark:
        existing_case.location = landmark
        existing_case.problem_desc = raw_report
        existing_case.save(update_fields=["location", "problem_desc", "updated_at"])
        reference = ensure_case_reference(existing_case)
        reply = f"นทีบันทึกจุดสังเกต «{landmark}» เพิ่มในเคส {reference} แล้วค่ะ"
        Message.objects.create(conversation=conversation, role="assistant", content=reply)
        yield {"type": "answer", "data": {
            "conversation_id": str(conversation.pk), "incident_id": existing_case.pk,
            "case_reference": reference, "incident_status": existing_case.get_status_display(),
            "reply": reply, "answer_checks": [], "priority": existing_case.priority,
            "problem": existing_case.problem, "vulnerable_people": existing_case.vulnerable_people,
        }}
        return
    status_reference = intake_case_reference(result, message)
    if status_reference and not confirmed:
        if conversation.channel == Conversation.Channel.LINE:
            cases = Incident.objects.filter(conversation__channel=Conversation.Channel.LINE,
                                            conversation__line_user_id=conversation.line_user_id)
        else:
            cases = Incident.objects.filter(conversation__channel=Conversation.Channel.WEB,
                                            conversation__citizen_session_id=conversation.citizen_session_id)
        if status_reference == "latest":
            incident = existing_case or cases.order_by("-reported_at", "-pk").first()
        else:
            incident = find_owned_case(cases, status_reference)
        if incident and getattr(result, "wants_case_details", False):
            reply = case_report_summary(incident)
        elif incident:
            reference = ensure_case_reference(incident)
            reply = f"เคส {reference} · {incident.get_status_display()}"
            updated = incident.status_updated_at or incident.reported_at
            if updated:
                reply += f"\nอัปเดตล่าสุด {timezone.localtime(updated):%d/%m/%Y %H:%M} น."
            if incident.public_status_note:
                reply += f"\n{incident.public_status_note}"
        else:
            reply = "ยังไม่พบเคสที่แจ้งไว้ในบัญชีนี้ค่ะ หากเพิ่งแจ้งเหตุ กรุณาส่งรายละเอียดและตำแหน่งให้ครบก่อนนะคะ"
        Message.objects.create(
            conversation=conversation, role="assistant", content=reply
        )
        yield {
            "type": "answer",
            "data": {
                "conversation_id": str(conversation.id),
                "incident_id": incident.pk if incident else None,
                "case_reference": ensure_case_reference(incident) if incident else None,
                "incident_status": incident.get_status_display() if incident else None,
                "reply": reply,
                "answer_checks": [],
                "priority": incident.priority if incident else None,
                "problem": incident.problem if incident else "",
                "vulnerable_people": incident.vulnerable_people if incident else [],
            },
        }
        return

    reply = str(result.agent_reply)
    if not user_pin and not result.is_same_as_login_location:
        answer_checks = []
    starts_new = (
        not user_pin and existing_case and getattr(result, "starts_new_incident", False)
    )
    if starts_new:
        reply = "เหตุนี้ต่างจากเคสที่เปิดอยู่ค่ะ กดแชตใหม่เพื่อแจ้งแยกเคสได้เลย"
    is_report = (
        not user_pin and (confirmed or result.reports_incident) and not starts_new
    )
    needs_local_lookup = getattr(result, "needs_user_location", False)
    needs_location = is_report and (
        (getattr(result, "needs_incident_location", False) or needs_local_lookup)
        if lat is None or lon is None
        else not result.is_same_as_login_location
    )
    action = "choose_location" if needs_location else None
    if not is_report and lookup_lat is None and needs_local_lookup:
        action = "share_user_location"
    if (
        not is_report
        or not result.problem.strip()
        or lat is None
        or lon is None
        or not result.is_same_as_login_location
    ):
        Message.objects.create(
            conversation=conversation, role="assistant", content=reply
        )
        yield {
            "type": "answer",
            "data": {
                **({"action": action} if action else {}),
                "conversation_id": str(conversation.id),
                "incident_id": None,
                "reply": reply,
                "answer_checks": answer_checks,
                "priority": result.priority if is_report else None,
                "problem": result.problem if is_report else "",
                "vulnerable_people": list(result.vulnerable_people)
                if is_report
                else [],
            },
        }
        return
    location = result.location or location_hint
    area = incident_area(lat, lon, matches_pin=result.is_same_as_login_location)
    incident, _ = Incident.objects.update_or_create(
        conversation=conversation,
        defaults={
            "latitude": lat,
            "longitude": lon,
            **area,
            **({"location": location} if location else {}),
            "problem": result.problem,
            "problem_desc": raw_report,
            "vulnerable_people": list(result.vulnerable_people),
            "priority": result.priority,
            **intake_fields(result, existing_case),
            "is_same_as_login_location": result.is_same_as_login_location,
        },
    )
    case_reference = ensure_case_reference(incident)
    if confirmed:
        reply = f"บันทึกเคส {case_reference} แล้วค่ะ ขอทวนข้อมูลที่คุณยืนยันนะคะ\n{message}"
    elif existing_case is None:
        reply = f"รับแจ้งเคส {case_reference} แล้วค่ะ\n{reply}"
    Message.objects.create(conversation=conversation, role="assistant", content=reply)
    access_check = record_access_report(incident, message)
    yield {
        "type": "answer",
        "data": {
            "access_check": access_check,
            "area": area,
            "answer_checks": answer_checks,
            "incident_status": incident.get_status_display(),
            "case_reference": case_reference,
            "conversation_id": str(conversation.id),
            "incident_id": incident.id,
            "reply": reply,
            "priority": result.priority,
            "problem": result.problem,
            "vulnerable_people": list(result.vulnerable_people),
        },
    }
