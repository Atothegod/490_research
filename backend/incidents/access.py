import uuid
from functools import wraps

from django.http import JsonResponse
from django.middleware.csrf import rotate_token
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST


ROLES = {
    "citizen": {"label": "ประชาชน", "destination": "chat"},
    "staff": {"label": "เจ้าหน้าที่", "destination": "dashboard"},
}


def landing(request):
    return render(request, "incidents/landing.html")


@never_cache
@require_http_methods(["GET", "POST"])
def role_login(request, role):
    selected = ROLES[role]
    error = ""
    if request.method == "POST":
        if request.POST.get("code", "").strip():
            request.session.cycle_key()
            request.session["portal_role"] = role
            request.session.pop("citizen_session_id", None)
            if role == "citizen":
                request.session["citizen_session_id"] = str(uuid.uuid4())
            rotate_token(request)
            return redirect(selected["destination"])
        error = "กรุณากรอกรหัสเข้าใช้งาน"
    return render(request, "incidents/landing.html", {"selected": selected, "error": error})


@require_POST
def logout(request):
    linked_call = bool(request.session.get("line_voice_thread"))
    request.session.flush()
    rotate_token(request)
    return redirect("line_call_entry" if linked_call else "landing")


def require_role(role, *, api=False):
    def decorate(view):
        @never_cache
        @wraps(view)
        def guarded(request, *args, **kwargs):
            if request.session.get("portal_role") == role and (
                role != "citizen" or request.session.get("citizen_session_id")
            ):
                return view(request, *args, **kwargs)
            if api:
                return JsonResponse({"error": "กรุณาเข้าสู่ระบบด้วยบทบาทที่กำหนด"}, status=403)
            return redirect(f"{role}_login")
        return guarded
    return decorate
