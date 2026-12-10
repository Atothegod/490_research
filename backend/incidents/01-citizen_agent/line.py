import base64
import hashlib
import hmac
import json
import os
import logging
import re
from decimal import Decimal

import requests
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone

from .agent import intake_fields, intake_history, reported_text, run_agent, summarize_status
from ..access_reports import record_access_report
from ..admin_geography import incident_area
from ..case_ids import ensure_case_reference, find_owned_case
from ..models import Conversation, Incident, LineEvent, LineSession, Message

logger = logging.getLogger(__name__)
REPLY_URL = "https://api.line.me/v2/bot/message/reply"
REPORT = "แจ้งเหตุน้ำท่วม"
TRACK = "ติดตามสถานะ"
CALL = "โทรขอความช่วยเหลือ"
NEW = "แจ้งเคสใหม่"
RESUME = "คุยต่อ"
EDIT = "แก้ไขเคส"
ASK_DETAILS = (
    "กรุณาเล่าก่อนว่าเกิดอะไรขึ้นและต้องการความช่วยเหลืออะไรค่ะ "
    "ถ้าทราบ ช่วยพิมพ์จุดสังเกตด้วย เช่น «ซอย 5 ข้างโรงเรียน»"
)
ASK_VULNERABLE = (
    "รับทราบค่ะ ขอถามเพิ่มว่ามีเด็กเล็ก ผู้สูงอายุ ผู้พิการ ผู้ป่วยติดเตียง "
    "หรือผู้บาดเจ็บอยู่ด้วยไหมคะ? หากไม่มี ตอบว่าไม่มีได้เลยค่ะ"
)
ASK_LOCATION = (
    "กด «เลือกจุดเกิดเหตุ» เพื่อเปิดแผนที่ LINE ค่ะ\n"
    "• ถ้าอยู่ที่จุดเกิดเหตุ ให้ใช้ตำแหน่งปัจจุบัน\n"
    "• ถ้าอยู่คนละที่ ให้เลือกสถานที่หรือเลื่อนหมุดไปที่จุดเกิดเหตุ\n"
    "ตรวจหมุดแล้วกดส่งตำแหน่งค่ะ"
)
PHONE = "0874919999"


def _valid_signature(body, signature, secret):
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(expected, signature or "")


def _text(text, choices=()):
    message = {"type": "text", "text": text[:5000]}
    if choices:
        message["quickReply"] = {"items": [
            {"type": "action", "action": {"type": "message", "label": label, "text": command}}
            for label, command in choices
        ]}
    return message


def _ask_location(prefix="", choices=()):
    prompt = _text(f"{prefix}\n{ASK_LOCATION}" if prefix else ASK_LOCATION, choices)
    prompt.setdefault("quickReply", {"items": []})["items"].insert(0, {
        "type": "action", "action": {"type": "location", "label": "เลือกจุดเกิดเหตุ"},
    })
    return prompt


def _reply(reply_token, message, access_token):
    if not reply_token or not access_token:
        return
    response = requests.post(
        REPLY_URL,
        headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
        json={"replyToken": reply_token, "messages": [message]},
        timeout=15,
    )
    response.raise_for_status()


def _conversation(user_id):
    return Conversation.objects.create(channel=Conversation.Channel.LINE, line_user_id=user_id)


def _cases(user_id):
    return Incident.objects.filter(
        conversation__channel=Conversation.Channel.LINE, conversation__line_user_id=user_id,
    ).order_by("-reported_at", "-pk")


def _case_picker(cases, command):
    return [(f"เคส {ensure_case_reference(case)}", f"{command} {ensure_case_reference(case)}") for case in cases[:10]]


def _status(cases, case_id=None, reference=None):
    case = find_owned_case(cases, reference) if reference else (cases.filter(pk=case_id).first() if case_id else cases.first())
    if case is None:
        return _text("ไม่พบเคสที่แจ้งผ่าน LINE บัญชีนี้ค่ะ")
    reference = ensure_case_reference(case)
    status = case.get_status_display()
    updated = case.status_updated_at or case.reported_at
    reply = f"เคส {reference} · {status}"
    if updated:
        reply += f"\nอัปเดตสถานะ {timezone.localtime(updated):%d/%m/%Y %H:%M} น."
    if case.public_status_note:
        try:
            note = summarize_status(status, case.public_status_note).strip()
        except Exception:
            logger.warning("LINE status summary unavailable")
            note = ""
        reply += "\n" + (note or case.public_status_note)
    return _text(reply, _case_picker(cases.exclude(pk=case.pk), TRACK))


def _call_message():
    return {
        "type": "flex", "altText": f"เบอร์ติดต่อ {PHONE}",
        "contents": {
            "type": "bubble",
            "body": {"type": "box", "layout": "vertical", "contents": [
                {"type": "text", "text": f"เบอร์ติดต่อ {PHONE}", "weight": "bold"},
            ]},
            "footer": {"type": "box", "layout": "vertical", "contents": [
                {"type": "button", "style": "primary", "color": "#1677D2",
                 "action": {"type": "uri", "label": f"โทร {PHONE}", "uri": f"tel:{PHONE}"}},
            ]},
        },
    }


def _activate(session, conversation, latitude=None, longitude=None, label=""):
    session.conversation = conversation
    session.latitude, session.longitude = latitude, longitude
    session.location_label = label
    session.save()


def _resume(session):
    latest = session.conversation.messages.last()
    if latest and latest.role == "user" and session.latitude is not None and session.longitude is not None:
        return _run_intake(session, latest)
    case = getattr(session.conversation, "incident", None)
    if case:
        choices = [(RESUME, RESUME), (EDIT, EDIT), (NEW, NEW)]
        last = session.conversation.messages.filter(role="assistant").last()
        prompt = last.content if last else "พิมพ์รายละเอียดเพิ่มเติมเกี่ยวกับเคสนี้ได้เลยค่ะ"
        return _text(f"คุยต่อเรื่องเคส {ensure_case_reference(case)}\n{prompt}", choices)
    choices = [(EDIT, EDIT)] if _cases(session.conversation.line_user_id).exists() else []
    if latest and latest.role == "user":
        return _text(ASK_VULNERABLE, choices)
    if session.latitude is not None and session.longitude is not None:
        return _text(f"รับหมุดแล้วค่ะ\n{ASK_DETAILS}", choices)
    return _text(ASK_DETAILS, choices)


def _run_intake(session, latest):
    conversation = session.conversation
    previous = list(conversation.messages.exclude(pk=latest.pk).order_by("-pk")[:20])
    raw_report = reported_text(conversation)
    existing = getattr(conversation, "incident", None)
    history = intake_history(reversed(previous), raw_report, existing)
    try:
        result = run_agent(
            current_time=timezone.localtime().isoformat(), history=history, message=latest.content,
            lat=float(session.latitude), lon=float(session.longitude), location_source="หมุดจุดเกิดเหตุที่ผู้ใช้ส่งใน LINE",
        )
    except Exception:
        logger.warning("LINE intake agent unavailable")
        return _text(
            "บันทึกข้อความไว้แล้ว แต่ระบบยังประมวลผลการแจ้งเหตุไม่สำเร็จ กดคุยต่อเพื่อลองอีกครั้งค่ะ",
            [(RESUME, RESUME)],
        )
    if existing and getattr(result, "starts_new_incident", False):
        reply = f"เหตุนี้ต่างจากเคสที่เปิดอยู่ค่ะ กด «{NEW}» เพื่อแจ้งแยกเคสได้เลย"
        Message.objects.create(conversation=conversation, role="assistant", content=reply)
        return _text(reply, [(NEW, NEW)])
    if not result.is_same_as_login_location:
        return _ask_location("เก็บข้อความไว้แล้วค่ะ หมุดล่าสุดยังไม่ตรงกับจุดเกิดเหตุ")
    if not getattr(result, "reports_incident", True) or not result.problem.strip():
        reply = str(result.agent_reply)
        Message.objects.create(conversation=conversation, role="assistant", content=reply)
        return _text(reply)
    place_description = (result.location or "").strip()
    incident, created = Incident.objects.update_or_create(
        conversation=conversation,
        defaults={"latitude": session.latitude, "longitude": session.longitude,
                  **incident_area(session.latitude, session.longitude),
                  **({"location": place_description} if place_description else {}),
                  "problem": result.problem, "problem_desc": raw_report,
                  "vulnerable_people": list(result.vulnerable_people),
                  "priority": result.priority, "is_same_as_login_location": result.is_same_as_login_location,
                  **intake_fields(result, existing)},
    )
    reference = ensure_case_reference(incident)
    record_access_report(incident, latest.content)
    reply = str(result.agent_reply)
    acknowledgement = f"รับแจ้งเคส {reference} แล้วค่ะ"
    response = f"{acknowledgement}\n{reply}" if created else reply
    if not incident.location:
        response += "\nถ้าทราบ ช่วยพิมพ์จุดสังเกตคร่าว ๆ เช่น ชื่อซอยหรืออาคารใกล้เคียงค่ะ"
    Message.objects.create(conversation=conversation, role="assistant", content=response)
    return _text(response)


def _intake(session, message, text):
    conversation = session.conversation
    if message.get("type") == "location":
        session.latitude = Decimal(str(message["latitude"]))
        session.longitude = Decimal(str(message["longitude"]))
        session.location_label = " ".join(filter(None, [message.get("title"), message.get("address")]))
        session.save(update_fields=["latitude", "longitude", "location_label", "updated_at"])
        latest = conversation.messages.last()
        if latest and latest.role == "user":
            return _run_intake(session, latest)
        case = getattr(conversation, "incident", None)
        if case:
            case.latitude, case.longitude = session.latitude, session.longitude
            case.is_same_as_login_location = True
            area = incident_area(case.latitude, case.longitude)
            for field, value in area.items():
                setattr(case, field, value)
            case.save(update_fields=["latitude", "longitude", "is_same_as_login_location", "updated_at", *area])
            description_prompt = (
                "ถ้าจุดสังเกตเปลี่ยน พิมพ์จุดสังเกตใหม่ได้ค่ะ" if case.location
                else "ถ้าทราบ ช่วยพิมพ์จุดสังเกตคร่าว ๆ เช่น ชื่อซอยหรืออาคารใกล้เคียงค่ะ"
            )
            return _text(f"อัปเดตหมุดของเคส {ensure_case_reference(case)} แล้วค่ะ\n{description_prompt}")
        if not conversation.messages.filter(role="user").exists():
            return _text("รับหมุดตำแหน่งไว้แล้วค่ะ กรุณาเล่าก่อนว่าเกิดเหตุอะไรขึ้นและต้องการความช่วยเหลืออะไรค่ะ")
        return _resume(session)
    if not text:
        return _resume(session)
    latest = Message.objects.create(conversation=conversation, role="user", content=text)
    if session.latitude is None or session.longitude is None:
        # Keep intake conversational: ask for event details first, then vulnerable people,
        # and request the pin only after those details exist.
        user_text = "\n".join(
            item.content for item in conversation.messages.filter(role="user").order_by("created_at")
        )
        vulnerable_known = any(word in user_text for word in (
            "ผู้สูงอายุ", "เด็ก", "ผู้พิการ", "พิการ", "ผู้ป่วย", "ติดเตียง", "บาดเจ็บ", "ไม่มี",
        ))
        if len(user_text.strip()) < 12:
            return _text(ASK_DETAILS)
        if not vulnerable_known:
            return _text(ASK_VULNERABLE)
        return _ask_location("ขอบคุณค่ะ ต่อไปขอหมุดจุดเกิดเหตุเพื่อระบุตำแหน่งให้ทีมตรวจสอบค่ะ")
    return _run_intake(session, latest)


def _case_reference(text, command):
    prefix = command + " "
    value = text[len(prefix):].strip() if text.startswith(prefix) else ""
    if value:
        return value
    match = re.search(r"CIT-\d{8}-[A-Z2-9]{8}|#\s*\d+", text, re.IGNORECASE)
    return match.group(0).replace("#", "").strip() if match else None


def _asks_status(text):
    normalized = text.strip().lower()
    return normalized == TRACK or any(phrase in normalized for phrase in (
        "สถานะเคส", "สถานะของเคส", "ติดตามเคส", "เคสถึงไหน", "เคสของฉันถึงไหน",
        "ความคืบหน้าเคส", "ความคืบหน้าของเคส",
    ))


@transaction.atomic
def _report(user_id, event_id, message, text):
    if event_id and not LineEvent.objects.get_or_create(event_id=event_id)[1]:
        return None
    session, _ = LineSession.objects.select_for_update().get_or_create(
        external_id=f"user:{user_id}", defaults={"conversation": lambda: _conversation(user_id)},
    )
    if text == NEW:
        if (session.latitude is not None and session.longitude is not None
                and not hasattr(session.conversation, "incident")
                and not session.conversation.messages.exists()):
            return _resume(session)
        _activate(session, _conversation(user_id))
        return _text(ASK_DETAILS)
    if text in (REPORT, RESUME):
        return _resume(session)
    if text == EDIT:
        choices = _case_picker(_cases(user_id), EDIT)
        return _text("เลือกเคสที่ต้องการแก้ไขค่ะ" if choices else "ยังไม่มีเคสให้แก้ไขค่ะ", choices)
    if case_reference := _case_reference(text, EDIT):
        case = find_owned_case(_cases(user_id), case_reference)
        if not case:
            return _text("ไม่พบเคสที่แจ้งผ่าน LINE บัญชีนี้ค่ะ")
        _activate(session, case.conversation, case.latitude, case.longitude)
        return _text(f"พิมพ์ข้อมูลที่ต้องการแก้ไข หรือส่งพิกัดใหม่สำหรับเคส {ensure_case_reference(case)} ได้เลยค่ะ")
    return _intake(session, message, text)


def _handle_event(event, access_token):
    source = event.get("source", {})
    user_id = source.get("userId")
    if source.get("type") != "user" or not user_id:
        return
    event_type = event.get("type")
    if event_type == "follow":
        reply = _text(f"สวัสดีค่ะ\n{ASK_DETAILS}")
    elif event_type == "message":
        message = event.get("message", {})
        text = message.get("text", "").strip()
        if text == CALL:
            reply = _call_message()
        elif _asks_status(text) or text.startswith(TRACK + " "):
            reference = _case_reference(text, TRACK)
            reply = _status(_cases(user_id), reference=reference)
        else:
            reply = _report(user_id, event.get("webhookEventId"), message, text)
    else:
        return
    if reply:
        _reply(event.get("replyToken"), reply, access_token)


def handle_line_webhook(request):
    secret = os.getenv("LINE_CHANNEL_SECRET", "").strip()
    access_token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
    if not secret:
        return JsonResponse({"error": "LINE_CHANNEL_SECRET is not configured"}, status=503)
    if not _valid_signature(request.body, request.headers.get("X-Line-Signature"), secret):
        return JsonResponse({"error": "invalid signature"}, status=400)
    try:
        payload = json.loads(request.body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"error": "invalid JSON"}, status=400)
    for event in payload.get("events", []):
        try:
            _handle_event(event, access_token)
        except Exception:
            logger.exception("LINE event processing failed")
            try:
                _reply(event.get("replyToken"), _text("ระบบประมวลผลไม่สำเร็จ กรุณาลองใหม่อีกครั้งค่ะ"), access_token)
            except Exception:
                logger.exception("LINE error reply failed")
    return JsonResponse({"ok": True})
