import base64
import hashlib
import hmac
import json
import os
import logging
from decimal import Decimal

import requests
from django.http import JsonResponse
from django.utils import timezone

from .agent import resource_fields, run_agent
from ..access_reports import record_access_report
from ..models import Conversation, Incident, LineSession, Message

logger = logging.getLogger(__name__)
REPLY_URL = "https://api.line.me/v2/bot/message/reply"


def _valid_signature(body, signature, secret):
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(expected, signature or "")


def _source_id(source):
    source_type = source.get("type", "unknown")
    value = source.get("userId") or source.get("groupId") or source.get("roomId")
    return f"{source_type}:{value}" if value else None


def _reply(reply_token, text, access_token):
    if not reply_token or not access_token:
        return
    response = requests.post(
        REPLY_URL,
        headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
        json={"replyToken": reply_token, "messages": [{"type": "text", "text": text[:5000]}]},
        timeout=15,
    )
    response.raise_for_status()


def _get_session(external_id, line_user_id):
    session = LineSession.objects.filter(external_id=external_id).select_related("conversation").first()
    if session:
        if line_user_id and session.conversation.line_user_id != line_user_id:
            session.conversation.line_user_id = line_user_id
            session.conversation.save(update_fields=["line_user_id"])
        return session
    conversation = Conversation.objects.create(
        channel=Conversation.Channel.LINE,
        line_user_id=line_user_id,
    )
    return LineSession.objects.create(external_id=external_id, conversation=conversation)


def _handle_event(event, access_token):
    reply_token = event.get("replyToken")
    source = event.get("source", {})
    external_id = _source_id(source)
    if not external_id:
        return
    session = _get_session(external_id, source.get("userId") or "")
    event_type = event.get("type")
    if event_type == "follow":
        _reply(reply_token, "สวัสดีค่ะ ฉันคือเจ้าหน้าที่ AI รับแจ้งเหตุ กรุณาส่งตำแหน่งผ่านปุ่ม + > ตำแหน่ง แล้วเล่าสถานการณ์ที่เกิดขึ้นค่ะ", access_token)
        return
    if event_type != "message":
        return
    message = event.get("message", {})
    if message.get("type") == "location":
        session.latitude = Decimal(str(message["latitude"]))
        session.longitude = Decimal(str(message["longitude"]))
        session.location_label = " ".join(filter(None, [message.get("title"), message.get("address")]))
        session.save(update_fields=["latitude", "longitude", "location_label", "updated_at"])
        _reply(reply_token, f"รับตำแหน่งแล้วค่ะ{': ' + session.location_label if session.location_label else ''}\nกรุณาเล่าสถานการณ์และความช่วยเหลือที่ต้องการ", access_token)
        return
    if message.get("type") != "text":
        _reply(reply_token, "ขณะนี้รองรับข้อความและตำแหน่งเท่านั้น กรุณาพิมพ์รายละเอียดเหตุหรือส่งตำแหน่งค่ะ", access_token)
        return
    text = message.get("text", "").strip()
    if not session.latitude or not session.longitude:
        _reply(reply_token, "ก่อนรับแจ้งเหตุ กรุณาส่งตำแหน่งปัจจุบันใน LINE โดยกดปุ่ม + แล้วเลือก ‘ตำแหน่ง’ ค่ะ", access_token)
        return
    previous = list(session.conversation.messages.all())
    history = "\n".join(f"{item.role}: {item.content}" for item in previous[-20:])
    Message.objects.create(conversation=session.conversation, role="user", content=text)
    result = run_agent(current_time=timezone.localtime().isoformat(), history=history, message=text, lat=float(session.latitude), lon=float(session.longitude))
    reply = str(result.agent_reply)
    Message.objects.create(conversation=session.conversation, role="assistant", content=reply)
    if not result.reports_incident:
        _reply(reply_token, reply, access_token)
        return
    incident, _ = Incident.objects.update_or_create(
        conversation=session.conversation,
        defaults={"latitude": session.latitude, "longitude": session.longitude, "location": result.location or session.location_label,
                  "problem": result.problem, "vulnerable_people": list(result.vulnerable_people),
                  "priority": result.priority, "is_same_as_login_location": result.is_same_as_login_location,
                  **resource_fields(result)},
    )
    record_access_report(incident, text)
    _reply(reply_token, reply, access_token)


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
                _reply(event.get("replyToken"), "ขออภัย ระบบประมวลผลไม่สำเร็จ กรุณาลองใหม่อีกครั้งค่ะ", access_token)
            except Exception:
                logger.exception("LINE error reply failed")
    return JsonResponse({"ok": True})
