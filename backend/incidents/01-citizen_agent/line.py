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

from .line_call import CALL_COMMAND, call_url
from .agent import (
    STAFF_CONTACT_DISPLAY, STAFF_CONTACT_NUMBER, STAFF_CONTACT_REPLY,
    intake_case_reference, intake_fields, intake_history, landmark_update, reported_text, run_agent, summarize_status,
)
from ..access_reports import record_access_report
from ..admin_geography import incident_area
from ..case_ids import case_report_summary, ensure_case_reference, find_owned_case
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
ASK_LOCATION = (
    "กด «เลือกจุดเกิดเหตุ» เพื่อเปิดแผนที่ LINE ค่ะ\n"
    "• ถ้าอยู่ที่จุดเกิดเหตุ ให้ใช้ตำแหน่งปัจจุบัน\n"
    "• ถ้าอยู่คนละที่ ให้เลือกสถานที่หรือเลื่อนหมุดไปที่จุดเกิดเหตุ\n"
    "ตรวจหมุดแล้วกดส่งตำแหน่งค่ะ"
)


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


def _ask_location(prefix="", choices=(), *, lookup_only=False):
    instructions = (
        "กด «แชร์ตำแหน่งปัจจุบัน» แล้วส่งตำแหน่งใน LINE เพื่อค้นข้อมูลใกล้คุณค่ะ"
        if lookup_only else ASK_LOCATION
    )
    prompt = _text(f"{prefix}\n{instructions}" if prefix else instructions, choices)
    prompt.setdefault("quickReply", {"items": []})["items"].insert(0, {
        "type": "action", "action": {"type": "location", "label": "แชร์ตำแหน่งปัจจุบัน" if lookup_only else "เลือกจุดเกิดเหตุ"},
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


def _status(cases, case_id=None, reference=None, *, details=False):
    case = find_owned_case(cases, reference) if reference else (cases.filter(pk=case_id).first() if case_id else cases.first())
    if case is None:
        return _text("ไม่พบเคสที่แจ้งผ่าน LINE บัญชีนี้ค่ะ")
    if details:
        return _text(case_report_summary(case))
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
        "type": "flex", "altText": f"ติดต่อเจ้าหน้าที่ {STAFF_CONTACT_DISPLAY}",
        "contents": {
            "type": "bubble",
            "body": {"type": "box", "layout": "vertical", "contents": [
                {"type": "text", "text": STAFF_CONTACT_REPLY, "wrap": True},
            ]},
            "footer": {"type": "box", "layout": "vertical", "contents": [
                {"type": "button", "style": "primary", "color": "#1677D2",
                 "action": {"type": "uri", "label": f"โทร {STAFF_CONTACT_DISPLAY}", "uri": f"tel:{STAFF_CONTACT_NUMBER}"}},
            ]},
        },
    }


def _activate(session, conversation, latitude=None, longitude=None, label=""):
    session.conversation = conversation
    session.latitude, session.longitude = latitude, longitude
    session.location_label = label
    session.pending_location = ""
    session.save()


def _resume(session):
    latest = session.conversation.messages.last()
    if session.pending_location:
        return _ask_location(lookup_only=session.pending_location == "lookup")
    if latest and latest.role == "user":
        return _run_intake(session, latest)
    case = getattr(session.conversation, "incident", None)
    if case:
        choices = [(TRACK, TRACK), (EDIT, EDIT), (NEW, NEW)]
        return _text(
            f"คุยต่อเรื่องเคส {ensure_case_reference(case)} ได้เลยค่ะ "
            "พิมพ์คำถามหรือข้อมูลเพิ่มเติมได้เลยนะคะ",
            choices,
        )
    choices = [(EDIT, EDIT)] if _cases(session.conversation.line_user_id).exists() else []
    if session.latitude is not None and session.longitude is not None:
        return _text(f"รับหมุดแล้วค่ะ\n{ASK_DETAILS}", choices)
    return _text(ASK_DETAILS, choices)


def _run_intake(session, latest, *, lookup_pin=None):
    conversation = session.conversation
    previous = list(conversation.messages.exclude(pk=latest.pk).order_by("-pk")[:20])
    raw_report = reported_text(conversation)
    existing = getattr(conversation, "incident", None)
    history = intake_history(reversed(previous), raw_report, existing)
    lat, lon = lookup_pin or (session.latitude, session.longitude)
    if lat is None and existing and not lookup_pin:
        lat, lon = existing.latitude, existing.longitude
    location_source = ("ตำแหน่งปัจจุบันที่ผู้ใช้แชร์เพื่อค้นข้อมูลใน LINE"
                       if lookup_pin else "หมุดจุดเกิดเหตุที่ผู้ใช้ส่งใน LINE")
    try:
        result = run_agent(
            current_time=timezone.localtime().isoformat(), history=history, message=latest.content,
            lat=lat, lon=lon, location_source=location_source,
        )
    except Exception:
        logger.warning("LINE intake agent unavailable")
        return _text(
            "บันทึกข้อความไว้แล้ว แต่ระบบยังประมวลผลการแจ้งเหตุไม่สำเร็จ กดคุยต่อเพื่อลองอีกครั้งค่ะ",
            [(RESUME, RESUME)],
        )
    landmark = landmark_update(result, latest.content, existing) if not lookup_pin else ""
    if landmark:
        existing.location = landmark
        existing.problem_desc = raw_report
        existing.save(update_fields=["location", "problem_desc", "updated_at"])
        reply = f"นทีบันทึกจุดสังเกต «{landmark}» เพิ่มในเคส {ensure_case_reference(existing)} แล้วค่ะ"
        Message.objects.create(conversation=conversation, role="assistant", content=reply)
        return _text(reply)
    status_reference = intake_case_reference(result, latest.content)
    if status_reference:
        cases = _cases(conversation.line_user_id)
        response = _status(
            cases, case_id=existing.pk if existing and status_reference == "latest" else None,
            reference=None if status_reference == "latest" else status_reference,
            details=getattr(result, "wants_case_details", False),
        )
        Message.objects.create(conversation=conversation, role="assistant", content=response["text"])
        return response
    if existing and not lookup_pin and getattr(result, "starts_new_incident", False):
        reply = f"เหตุนี้ต่างจากเคสที่เปิดอยู่ค่ะ กด «{NEW}» เพื่อแจ้งแยกเคสได้เลย"
        Message.objects.create(conversation=conversation, role="assistant", content=reply)
        return _text(reply, [(NEW, NEW)])
    reply = str(result.agent_reply)
    is_report = not lookup_pin and getattr(result, "reports_incident", True)
    has_pin = lat is not None and lon is not None
    needs_lookup = getattr(result, "needs_user_location", False)
    needs_incident_pin = is_report and (
        (getattr(result, "needs_incident_location", False) or needs_lookup)
        if not has_pin else not result.is_same_as_login_location
    )
    if needs_incident_pin or (not is_report and not has_pin and needs_lookup):
        session.pending_location = "incident" if needs_incident_pin else "lookup"
        session.save(update_fields=["pending_location", "updated_at"])
        Message.objects.create(conversation=conversation, role="assistant", content=reply)
        return _ask_location(reply, lookup_only=not needs_incident_pin)
    if not is_report or not has_pin or not result.problem.strip():
        Message.objects.create(conversation=conversation, role="assistant", content=reply)
        return _text(reply)
    place_description = (result.location or "").strip()
    incident, created = Incident.objects.update_or_create(
        conversation=conversation,
        defaults={"latitude": lat, "longitude": lon,
                  **incident_area(lat, lon),
                  **({"location": place_description} if place_description else {}),
                  "problem": result.problem, "problem_desc": raw_report,
                  "vulnerable_people": list(result.vulnerable_people),
                  "priority": result.priority, "is_same_as_login_location": result.is_same_as_login_location,
                  **intake_fields(result, existing)},
    )
    reference = ensure_case_reference(incident)
    record_access_report(incident, latest.content)
    acknowledgement = f"รับแจ้งเคส {reference} แล้วค่ะ"
    response = f"{acknowledgement}\n{reply}" if created else reply
    Message.objects.create(conversation=conversation, role="assistant", content=response)
    return _text(response)


def _intake(session, message, text):
    conversation = session.conversation
    if message.get("type") == "location":
        lat = Decimal(str(message["latitude"]))
        lon = Decimal(str(message["longitude"]))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return _text("พิกัดไม่ถูกต้อง กรุณาส่งตำแหน่งใหม่ค่ะ")
        pending = session.pending_location
        case = getattr(conversation, "incident", None)
        latest_user = conversation.messages.filter(role="user").last() if pending or case is None else None
        session.pending_location = ""
        if pending == "lookup" and latest_user:
            session.save(update_fields=["pending_location", "updated_at"])
            return _run_intake(session, latest_user, lookup_pin=(lat, lon))
        session.latitude = lat
        session.longitude = lon
        session.location_label = " ".join(filter(None, [message.get("title"), message.get("address")]))
        session.save(update_fields=["latitude", "longitude", "location_label", "pending_location", "updated_at"])
        latest = latest_user or conversation.messages.last()
        if latest and latest.role == "user":
            return _run_intake(session, latest)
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
            return _text("รับหมุดตำแหน่งไว้แล้วค่ะ กรุณาเล่าก่อนว่าเกิดเหตุอะไรขึ้น ต้องการความช่วยเหลืออะไร และจุดสังเกตถ้าทราบค่ะ")
        return _resume(session)
    if not text:
        return _resume(session)
    latest = Message.objects.create(conversation=conversation, role="user", content=text)
    if session.pending_location:
        session.pending_location = ""
        session.save(update_fields=["pending_location", "updated_at"])
    return _run_intake(session, latest)


def _case_reference(text, command):
    prefix = command + " "
    value = text[len(prefix):].strip() if text.startswith(prefix) else ""
    if value:
        return value
    match = re.search(r"CIT-\d{8}-[A-Z2-9]{8}|#\s*\d+", text, re.IGNORECASE)
    return match.group(0).replace("#", "").strip() if match else None


@transaction.atomic
def _report(user_id, event_id, message, text):
    if event_id and not LineEvent.objects.get_or_create(event_id=event_id)[1]:
        return None
    session, _ = LineSession.objects.select_for_update().get_or_create(
        external_id=f"user:{user_id}", defaults={"conversation": lambda: _conversation(user_id)},
    )
    conversation = Conversation.objects.select_for_update().get(pk=session.conversation_id)
    if text == CALL_COMMAND:
        if conversation.handled_by_id:
            return _text("เจ้าหน้าที่กำลังดูแลบทสนทนานี้ พิมพ์ต่อใน LINE ได้เลยค่ะ")
        url = call_url(conversation)
        if not url:
            return _text("ยังเปิดบริการคุยด้วยเสียงไม่ได้ กรุณาพิมพ์คุยกับนทีใน LINE ค่ะ")
        return _text(f"กดลิงก์เพื่อคุยกับนทีด้วยเสียงค่ะ ลิงก์ใช้ได้ครั้งเดียวภายใน 10 นาที\n{url}")
    if conversation.handled_by_id and text != NEW:
        if message.get("type") == "location":
            text = f'ส่งตำแหน่ง: {message["latitude"]}, {message["longitude"]}'
        if text:
            Message.objects.create(conversation=conversation, role="user", content=text)
        return None
    if text == CALL:
        return _call_message()
    if text == TRACK or text.startswith(TRACK + " "):
        response = _status(_cases(user_id), reference=_case_reference(text, TRACK))
        Message.objects.create(conversation=conversation, role="user", content=text)
        Message.objects.create(conversation=conversation, role="assistant", content=response["text"])
        return response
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
    if text.startswith(EDIT + " ") and (case_reference := _case_reference(text, EDIT)):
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
