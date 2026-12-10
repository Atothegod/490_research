from importlib import import_module
import os

import requests
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import OuterRef, Q, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from ..access import require_role
from ..models import Conversation, Message

from .line_call import citizen_scope


def _scope(user):
    conversations = Conversation.objects.filter(channel__in=(Conversation.Channel.WEB, Conversation.Channel.LINE))
    if user.is_active and user.is_superuser:
        return conversations
    assignment = import_module("incidents.02-resource_agent.operations")._assignment(user)
    level = assignment.Level
    province = Q(incident__province__in=(assignment.province, f"จ.{assignment.province}"))
    if assignment.level == level.PROVINCE:
        return conversations.filter(province | Q(incident__province="") | Q(incident__isnull=True))
    conversations = conversations.filter(province, incident__amphoe=assignment.amphoe)
    if assignment.level == level.SUBDISTRICT:
        conversations = conversations.filter(incident__tambon=assignment.tambon)
    return conversations


def _message(row):
    return {"id": row.pk, "role": row.role, "content": row.content, "at": row.created_at.isoformat()}


def _state(row, user):
    return {
        "handled": row.handled_by_id is not None,
        "mine": row.handled_by_id == user.pk,
        "handler": row.handled_by.get_full_name() or row.handled_by.get_username() if row.handled_by else "",
    }


@login_required(login_url="dashboard_login")
@never_cache
@require_GET
def inbox_page(request):
    _scope(request.user)
    return render(request, "incidents/staff_inbox.html")


@login_required(login_url="dashboard_login")
@never_cache
@require_GET
def inbox_threads(request):
    threads = _scope(request.user)
    channel = request.GET.get("channel")
    if channel in (Conversation.Channel.WEB, Conversation.Channel.LINE):
        threads = threads.filter(channel=channel)
    latest = Message.objects.filter(conversation_id=OuterRef("pk")).order_by("-pk")
    threads = threads.annotate(last_id=Subquery(latest.values("pk")[:1]),
                               preview=Subquery(latest.values("content")[:1]))
    threads = threads.filter(last_id__isnull=False).select_related("incident", "handled_by").order_by("-last_id")
    data = []
    for row in threads[:100]:
        case = getattr(row, "incident", None)
        data.append({
            "id": row.pk, "channel": row.channel,
            "title": case.problem[:100] if case else f"บทสนทนา {str(row.pk)[:8]}",
            "reference": case.external_incident_id if case else None,
            "preview": row.preview[:200], **_state(row, request.user),
        })
    return JsonResponse({"threads": data})


@login_required(login_url="dashboard_login")
@never_cache
@require_GET
def inbox_thread(request, conversation_id):
    row = get_object_or_404(_scope(request.user).select_related("handled_by"), pk=conversation_id)
    messages = row.messages.order_by("-pk")
    before = request.GET.get("before", "")
    if before.isascii() and before.isdecimal() and len(before) < 19:
        messages = messages.filter(pk__lt=int(before))
    page = list(messages[:101])
    return JsonResponse({
        "id": row.pk, "channel": row.channel, **_state(row, request.user),
        "messages": [_message(item) for item in reversed(page[:100])],
        "more": len(page) > 100,
    })


def _push_line(row, text):
    token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
    if not token or not row.line_user_id:
        raise requests.RequestException("LINE push is unavailable")
    response = requests.post(
        "https://api.line.me/v2/bot/message/push",
        headers={"Authorization": f"Bearer {token}"},
        json={"to": row.line_user_id, "messages": [{"type": "text", "text": text}]},
        timeout=8,
    )
    response.raise_for_status()


@login_required(login_url="dashboard_login")
@never_cache
@require_POST
@transaction.atomic
def inbox_action(request, conversation_id):
    row = get_object_or_404(_scope(request.user).select_for_update(of=("self",)), pk=conversation_id)
    action = request.POST.get("action")
    if action == "take" and row.handled_by_id in (None, request.user.pk):
        row.handled_by = request.user
        row.save(update_fields=["handled_by"])
    elif action == "release" and (row.handled_by_id == request.user.pk or request.user.is_superuser):
        row.handled_by = None
        row.save(update_fields=["handled_by"])
    elif action == "reply" and row.handled_by_id == request.user.pk:
        text = request.POST.get("message", "").strip()
        if not text or len(text) > 5000:
            return JsonResponse({"error": "กรุณาพิมพ์ข้อความ 1–5,000 ตัวอักษร"}, status=400)
        if row.channel == Conversation.Channel.LINE:
            try:
                _push_line(row, text)
            except requests.RequestException:
                return JsonResponse({"error": "ส่งข้อความผ่าน LINE ไม่สำเร็จ กรุณาลองใหม่"}, status=502)
        message = Message.objects.create(conversation=row, role="staff", author=request.user, content=text)
        return JsonResponse({"message": _message(message)})
    else:
        return JsonResponse({"error": "สถานะการดูแลเปลี่ยนไป กรุณาเปิดบทสนทนาอีกครั้ง"}, status=409)
    return JsonResponse(_state(row, request.user))


@require_role("citizen", api=True)
@require_GET
def citizen_inbox_updates(request, conversation_id):
    row = get_object_or_404(Conversation.objects.filter(**citizen_scope(request)), pk=conversation_id)
    after = request.GET.get("after", "")
    cursor = int(after) if after.isascii() and after.isdecimal() and len(after) < 19 else 0
    messages = row.messages.filter(role="staff", pk__gt=cursor).order_by("pk")[:100]
    case = getattr(row, "incident", None)
    pin = None
    if case and case.latitude is not None and case.longitude is not None:
        pin = {"latitude": float(case.latitude), "longitude": float(case.longitude), "landmark": case.location}
    return JsonResponse({
        "handled": row.handled_by_id is not None,
        "messages": [_message(item) for item in messages],
        "incident_pin": pin,
    })
