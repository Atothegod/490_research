import os
import uuid
from hashlib import sha256
from urllib.parse import quote, urlencode, urlsplit

from django.core import signing
from django.db import transaction
from django.middleware.csrf import rotate_token
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from ..models import Conversation, LineEvent

CALL_COMMAND = "โทรหานที"
TICKET_AGE = 600
SALT = "citizen-agent.line-voice"
SESSION_THREAD = "line_voice_thread"


def _signer():
    secret = os.getenv("LINE_CHANNEL_SECRET", "").strip()
    return signing.TimestampSigner(key=secret, salt=SALT, fallback_keys=[]) if secret else None


def public_origin():
    value = os.getenv("NGROK_DOMAIN", "").strip()
    url = urlsplit(value if "://" in value else "https://" + value)
    if url.scheme == "https" and url.hostname and url.netloc == url.hostname and url.path in ("", "/"):
        return f"https://{url.hostname}"
    return ""


def call_url(conversation):
    origin, signer = public_origin(), _signer()
    if not origin or not signer:
        return None
    ticket = signer.sign_object({"thread": str(conversation.pk), "nonce": uuid.uuid4().hex})
    return origin + reverse("line_call_entry") + "?" + urlencode({"ticket": ticket, "openExternalBrowser": 1})


def citizen_scope(request):
    if thread := request.session.get(SESSION_THREAD):
        return {"pk": thread, "channel": Conversation.Channel.LINE}
    return {"channel": Conversation.Channel.WEB, "citizen_session_id": request.session["citizen_session_id"]}


def citizen_conversation(request, conversation_id):
    scope = citizen_scope(request)
    query = Conversation.objects.filter(**scope)
    if conversation_id:
        return query.filter(pk=conversation_id).first()
    if "pk" in scope:
        return query.first()
    return Conversation.objects.create(**scope)


@never_cache
@require_http_methods(["GET", "POST"])
def entry(request):
    ticket = request.POST.get("ticket") if request.method == "POST" else request.GET.get("ticket")
    context = {"ticket": ticket or ""}
    basic_id = os.getenv("LINE_OA_BASIC_ID", "").strip()
    if basic_id:
        context["oa_url"] = f"https://line.me/R/oaMessage/{quote(basic_id, safe='')}/?{quote(CALL_COMMAND, safe='')}"
    if request.method == "POST":
        try:
            signer = _signer()
            if not signer or not ticket or len(ticket) > 1024:
                raise signing.BadSignature
            data = signer.unsign_object(ticket, max_age=TICKET_AGE)
            thread = Conversation.objects.get(pk=data["thread"], channel=Conversation.Channel.LINE)
            digest = sha256(data["nonce"].encode()).hexdigest()
            with transaction.atomic():
                if not LineEvent.objects.get_or_create(event_id=digest)[1]:
                    raise signing.BadSignature
            request.session.flush()
            request.session["portal_role"] = "citizen"
            request.session["citizen_session_id"] = str(uuid.uuid4())
            request.session[SESSION_THREAD] = str(thread.pk)
            request.session.set_expiry(3600)
            rotate_token(request)
            return redirect("chat")
        except (signing.BadSignature, Conversation.DoesNotExist, KeyError, TypeError, ValueError):
            context.update(ticket="", error="ลิงก์หมดอายุหรือถูกใช้แล้ว กรุณาขอลิงก์ใหม่ใน LINE")
            return render(request, "incidents/line_call_entry.html", context, status=400)
    return render(request, "incidents/line_call_entry.html", context)
