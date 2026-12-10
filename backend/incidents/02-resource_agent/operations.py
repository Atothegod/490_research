from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q, Sum
from urllib.parse import urlencode
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from ..models import OperationsAssignment, Resource, ResourcePlanDraft, ResourcePlanQuota
from ..views import dashboard as incident_dashboard
from .stock_transfers import StockChanged, apply_stock_transfer
from .v2.province_plan import OUTCOME_LABELS

PROVINCE = "สงขลา"
LEVEL = OperationsAssignment.Level
JOB = ResourcePlanDraft.JobState
STATUS = ResourcePlanDraft.Status


def _assignment(user):
    if user.is_superuser and user.is_active:
        return OperationsAssignment(level=LEVEL.PROVINCE, province=PROVINCE)
    assignment = OperationsAssignment.objects.filter(user=user, province=PROVINCE).first()
    if not user.is_active or not assignment:
        raise PermissionDenied("บัญชีนี้ยังไม่ได้รับมอบหมายพื้นที่ปฏิบัติการ")
    if (assignment.level not in LEVEL.values
            or (assignment.level != LEVEL.PROVINCE and not assignment.amphoe.strip())
            or (assignment.level == LEVEL.SUBDISTRICT and not assignment.tambon.strip())):
        raise PermissionDenied("ขอบเขตบัญชีเจ้าหน้าที่ยังไม่ครบ")
    return assignment


def _area(request, assignment):
    amphoe = assignment.amphoe if assignment.level != LEVEL.PROVINCE else request.GET.get("amphoe", "")[:120]
    tambon = assignment.tambon if assignment.level == LEVEL.SUBDISTRICT else request.GET.get("tambon", "")[:120]
    return amphoe, tambon if amphoe else ""


def _scope(rows, amphoe, tambon):
    if amphoe:
        rows = rows.filter(amphoe=amphoe)
    if tambon:
        rows = rows.filter(tambon=tambon)
    return rows


def _plans(assignment):
    plans = ResourcePlanDraft.objects.filter(province=assignment.province)
    if assignment.level != LEVEL.PROVINCE:
        plans = plans.filter(Q(district=assignment.amphoe) | Q(district=""))
        if assignment.level == LEVEL.DISTRICT:
            plans = plans.filter(Q(district=assignment.amphoe) | Q(status__in=(STATUS.APPROVED, STATUS.CLOSED)))
        else:
            plans = plans.filter(status__in=(STATUS.APPROVED, STATUS.CLOSED), job_state=JOB.READY)
    return plans


def _area_totals(rows, amphoe, tambon):
    group_by = ("amphoe", "tambon") if amphoe else ("amphoe",)
    return list(rows.values(*group_by).annotate(
        total=Count("pk"), critical=Count("pk", filter=Q(priority="CRITICAL")),
    ).order_by(*group_by)) if not tambon else []


def _label_wait(cases, as_of):
    for case in cases:
        if case.reported_at:
            minutes = max(0, int((as_of - case.reported_at).total_seconds() // 60))
            hours, remaining = divmod(minutes, 60)
            case.wait_label = f"{hours} ชม. {remaining} นาที" if hours else f"{remaining} นาที"


@never_cache
@require_safe
def dashboard(request):
    legacy_session = request.session.get("portal_role") == "staff"
    if not request.user.is_authenticated:
        if legacy_session:
            return incident_dashboard(request)
        return redirect_to_login(request.get_full_path(), reverse("dashboard_login"))
    assignment = _assignment(request.user)
    amphoe, tambon = _area(request, assignment)
    tab = request.GET.get("tab", "map")
    if tab == "reports":
        return incident_dashboard(request, province=assignment.province,
                                  amphoe="" if assignment.level == LEVEL.PROVINCE else assignment.amphoe,
                                  tambon=assignment.tambon if assignment.level == LEVEL.SUBDISTRICT else "")
    if tab == "inventory":
        return inventory(request)
    if tab == "documents":
        return documents(request)
    plans = _plans(assignment)
    parent = None
    if amphoe:
        parent = plans.filter(district="", status=STATUS.APPROVED,
                              quotas__amphoe=amphoe, quotas__receipt__isnull=False).order_by("-pk").first()
    can_draft = (not amphoe and assignment.level == LEVEL.PROVINCE) or (
        parent is not None and assignment.level in (LEVEL.PROVINCE, LEVEL.DISTRICT)
    )
    scoped_plans = plans.filter(district=amphoe)
    plan_key = request.GET.get("plan", "")
    current = None
    if plan_key.isascii() and plan_key.isdigit() and len(plan_key) <= 18:
        current = plans.filter(pk=plan_key, district__in=("", amphoe)).first()
    if plan_key != "none":
        if not current and request.session.get("active_plan_id"):
            current = scoped_plans.filter(pk=request.session["active_plan_id"]).first()
        if not current:
            current = scoped_plans.filter(job_state=JOB.READY).order_by("-pk").first()
    district_actions = {}
    if not amphoe and assignment.level == LEVEL.PROVINCE:
        approved = plans.filter(district="", status=STATUS.APPROVED).order_by("-pk").first()
        if approved:
            destinations = approved.quotas.filter(receipt__isnull=False).values_list("amphoe", flat=True)
            district_actions = {name: {"parent": approved.pk} for name in destinations}
            district_drafts = plans.filter(parent=approved, job_state=JOB.READY).order_by("-pk")
            for child in district_drafts:
                action = district_actions.get(child.district)
                if action is not None and "url" not in action:
                    action["url"] = reverse("dashboard") + "?" + urlencode({
                        "amphoe": child.district, "plan": child.pk, "preview": "1",
                    })
                    action["routes"] = [route for route in child.payload.get("route_previews", [])
                                        if route.get("stage") == "amphoe"]
                    action["shipments"] = list(child.quotas.filter(
                        amphoe=child.district, tambon="",
                    ).values("resource", "unit").annotate(
                        quantity=Sum("reserved_quantity"),
                    ).order_by("resource"))
    plan_choices = scoped_plans.filter(job_state=JOB.READY).order_by("-pk")[:30]
    return incident_dashboard(request, province=assignment.province, amphoe=amphoe, tambon=tambon,
                              plan=current, plan_parent=parent, can_draft=can_draft,
                              plan_choices=plan_choices, district_actions=district_actions)


@login_required(login_url="dashboard_login")
@never_cache
@require_safe
def inventory(request):
    assignment = _assignment(request.user)
    amphoe, tambon = _area(request, assignment)
    rows = Resource.objects.filter(province__in=(assignment.province, f"จ.{assignment.province}"))
    if request.GET.get("stock") == "province" and assignment.level == LEVEL.PROVINCE:
        rows = rows.filter(provincial_stock=True)
    else:
        rows = _scope(rows, amphoe, "")
        if tambon:
            rows = rows.filter(Q(tambon=tambon) | Q(tambon=""))
        if assignment.level != LEVEL.PROVINCE:
            rows = rows.filter(provincial_stock=False)
    search = request.GET.get("q", "")[:100].strip()
    if search:
        rows = rows.filter(Q(resource_name__icontains=search) | Q(resource_id__icontains=search))
    locations = _scope(Resource.objects.filter(province=assignment.province), *(
        (assignment.amphoe, assignment.tambon) if assignment.level != LEVEL.PROVINCE else ("", "")
    ))
    return render(request, "incidents/dashboard_inventory.html", {
        "assignment": assignment, "amphoe": amphoe, "tambon": tambon, "search": search,
        "stock_filter": request.GET.get("stock", ""),
        "districts": locations.order_by("amphoe").values_list("amphoe", flat=True).distinct(),
        "tambons": locations.filter(amphoe=amphoe).exclude(tambon="").order_by("tambon").values_list("tambon", flat=True).distinct(),
        "rows": Paginator(rows.order_by("amphoe", "tambon", "resource_name", "pk"), 40).get_page(request.GET.get("page")),
        "tab_shell": True,
    })


@login_required(login_url="dashboard_login")
@never_cache
@require_safe
def documents(request):
    assignment = _assignment(request.user)
    return render(request, "incidents/dashboard_documents.html", {
        "assignment": assignment, "plans": _plans(assignment).order_by("-pk")[:50],
        "tab_shell": True,
    })


@login_required(login_url="dashboard_login")
@never_cache
@require_POST
def create_province_plan(request):
    assignment = _assignment(request.user)
    district = request.POST.get("district", "")[:120]
    if assignment.level != LEVEL.PROVINCE and (assignment.level != LEVEL.DISTRICT or district != assignment.amphoe):
        raise PermissionDenied
    parent = None
    if district:
        parent = _plans(assignment).filter(
            pk=request.POST.get("parent", "") if request.POST.get("parent", "").isdigit() else None,
            district="", status=STATUS.APPROVED,
        ).first()
        if not parent or not parent.quotas.filter(amphoe=district, receipt__isnull=False).exists():
            raise Http404
    plans = _plans(assignment).filter(district=district)
    existing = plans.filter(job_state__in=(JOB.QUEUED, JOB.RUNNING)).first()
    if existing:
        draft = existing
    else:
        try:
            with transaction.atomic():
                draft = plans.create(
                    province=assignment.province, created_by=request.user,
                    job_state=JOB.QUEUED, district=district, parent=parent, payload={"staged": True},
                )
        except IntegrityError:
            draft = plans.filter(job_state__in=(JOB.QUEUED, JOB.RUNNING)).first()
            if draft is None:
                raise
    if request.POST.get("map") == "1":
        request.session["active_plan_id"] = draft.pk
        query = {"plan": draft.pk}
        if district:
            query.update(amphoe=district, preview="1")
        return redirect(reverse("dashboard") + "?" + urlencode(query))
    return redirect("dashboard_plan_document", pk=draft.pk)


def _document_context(draft, assignment, rows, request):
    amphoe, tambon = _area(request, assignment)
    amphoe = draft.district or amphoe
    province_only = draft.payload.get("province_only")
    if province_only:
        tambon = ""
    rows = _scope(rows, amphoe, tambon)
    group_by = ("resource", "unit", "amphoe", "tambon") if amphoe and not province_only else ("resource", "unit", "amphoe")
    overview = draft.payload.get("plan_mode") == "stock_overview"
    hierarchical = draft.payload.get("distribution") == "province_amphoe_tambon_case"
    summary = rows.exclude(resource="").exclude(outcome="IN_PROGRESS").values(*group_by).annotate(
        total_requested=Sum("requested"), total_allocated=Sum("proposed" if overview else "allocated"),
    ).annotate(shortage=F("total_requested") - F("total_allocated")).order_by(*group_by)
    summary_page = Paginator(summary, 25).get_page(request.GET.get("summary_page"))
    if hierarchical:
        quotas = _scope(draft.quotas.all(), amphoe, tambon)
        quotas = quotas.exclude(tambon="") if amphoe and not province_only else quotas.filter(tambon="")
        projected = {
            tuple(row[key] for key in group_by): row
            for row in quotas.values(*group_by).annotate(
                total_reserved=Sum("reserved_quantity"), distributed=Sum("allocated_quantity"),
            )
        }
        for row in summary_page:
            quota = projected.get(tuple(row[key] for key in group_by), {})
            row["quota"] = quota.get("total_reserved", 0)
            row["distributed"] = quota.get("distributed", 0) if not amphoe else row["total_allocated"]
            row["shortage"] = row["total_requested"] - row["quota"]
    outcomes = rows.values("outcome").annotate(count=Count("pk")).order_by("outcome")
    # Only OSRM geometries are drawn. The table still includes every allocation.
    stage = "province" if draft.payload.get("province_only") else ("tambon" if tambon else "amphoe" if amphoe else "province")
    lines = [
        step for step in draft.payload.get("route_previews", []) if hierarchical and step.get("stage") == stage
        and (not amphoe or step["amphoe"] == amphoe)
        and (not tambon or step["tambon"] == tambon)
    ]
    case_page = Paginator(rows.order_by("reported_at", "incident_id"), 30).get_page(
        request.GET.get("page"),
    ) if tambon and not province_only else None
    if case_page is not None:
        if draft.cutoff_at:
            _label_wait(case_page, draft.cutoff_at)
        for case in case_page:
            case.outcome_label = OUTCOME_LABELS[case.outcome]
    can_approve = (assignment.level == LEVEL.PROVINCE or (
        assignment.level == LEVEL.DISTRICT and draft.district == assignment.amphoe
    )) and _ready_to_publish(draft)
    if can_approve:
        can_approve = not _plans(assignment).filter(district=draft.district).exclude(pk=draft.pk).filter(
            Q(status=STATUS.APPROVED) | Q(approved_at__gte=draft.cutoff_at),
        ).exists()
    receiving_districts = []
    if province_only and draft.status == STATUS.APPROVED and assignment.level != LEVEL.SUBDISTRICT:
        receiving_districts = list(_scope(
            draft.quotas.filter(receipt__isnull=False), amphoe, "",
        ).order_by("amphoe").values_list("amphoe", flat=True).distinct())
    return {
        "assignment": assignment, "draft": draft, "amphoe": amphoe, "tambon": tambon,
        "areas": [] if province_only and amphoe else _area_totals(rows, amphoe, tambon),
        "summary_page": summary_page,
        "outcomes": [{"label": OUTCOME_LABELS[row["outcome"]], "count": row["count"]} for row in outcomes],
        "lines": lines,
        "has_mock_points": any(line.get("mock_coordinates") for line in lines),
        "case_page": case_page,
        "can_approve": can_approve,
        "overview": overview,
        "receiving_districts": receiving_districts,
        "hierarchical": hierarchical,
    }


def _ready_to_publish(draft):
    if (not draft.cutoff_at or draft.payload.get("solver_status") != "OPTIMAL"
            or draft.payload.get("distribution") != "province_amphoe_tambon_case"):
        return False
    if draft.payload.get("plan_mode") == "stock_overview":
        return draft.case_results.exists()
    if draft.payload.get("province_only"):
        return draft.quotas.filter(tambon="", reserved_quantity__gt=0).exists()
    return draft.case_results.filter(allocated__gt=0).exists()


@login_required(login_url="dashboard_login")
@never_cache
@require_safe
def plan_progress(request, pk):
    assignment = _assignment(request.user)
    draft = _plans(assignment).filter(pk=pk).first()
    if draft is None or (draft.district and assignment.level == LEVEL.DISTRICT and draft.district != assignment.amphoe):
        raise Http404
    payload = draft.payload if draft.job_state == JOB.READY else {}
    return JsonResponse({
        "state": draft.job_state,
        "error": "ระบบจัดทำร่างแผนไม่สำเร็จ กรุณาเริ่มร่างใหม่" if draft.job_state == JOB.FAILED else "",
        "province_only": payload.get("province_only", False),
        "routes": payload.get("route_previews", []),
        "review": payload.get("review") or {},
        "plan_mode": payload.get("plan_mode", ""),
        "case_count": payload.get("case_count", 0),
        "group_count": payload.get("group_count", 0),
    })


@login_required(login_url="dashboard_login")
@never_cache
@require_safe
def operations_document(request, pk):
    assignment = _assignment(request.user)
    try:
        draft = _plans(assignment).select_related("created_by", "approved_by").get(pk=pk)
    except ResourcePlanDraft.DoesNotExist as error:
        raise Http404 from error
    if request.GET.get("map") == "1" and draft.job_state == JOB.READY:
        return redirect(reverse("dashboard") + "?" + urlencode({"plan": draft.pk, "amphoe": draft.district}))
    return render(request, "incidents/operations_document.html",
                  _document_context(draft, assignment, draft.case_results.all(), request))


@login_required(login_url="dashboard_login")
@never_cache
@require_POST
def change_province_plan(request, pk):
    assignment = _assignment(request.user)
    action = request.POST.get("action")
    draft = _plans(assignment).filter(pk=pk, job_state=JOB.READY).first()
    if draft is None:
        raise Http404
    if assignment.level != LEVEL.PROVINCE and not (assignment.level == LEVEL.DISTRICT and draft.district == assignment.amphoe):
        raise PermissionDenied
    if action == "continue_demo":
        if (assignment.level != LEVEL.PROVINCE or draft.district
                or draft.payload.get("solver_status") != "FEASIBLE"
                or not draft.payload.get("staged")):
            return HttpResponse("แผนนี้ไม่เข้าเงื่อนไขสำหรับดำเนินการสาธิต", status=409)
        try:
            with transaction.atomic():
                locked = ResourcePlanDraft.objects.select_for_update().get(pk=pk)
                if locked.status == STATUS.DRAFT:
                    apply_stock_transfer(locked)
                    _plans(assignment).filter(pk=pk, status=STATUS.DRAFT).update(
                        status=STATUS.APPROVED, approved_by=request.user, approved_at=timezone.now(),
                    )
                elif locked.status != STATUS.APPROVED:
                    return HttpResponse("สถานะแผนเปลี่ยนไปแล้ว", status=409)
        except StockChanged:
            return HttpResponse("สต็อกเปลี่ยนหลังสร้างร่าง กรุณาสร้างแผนใหม่", status=409)
        districts = list(draft.quotas.filter(receipt__isnull=False)
                         .values_list("amphoe", flat=True).distinct().order_by("amphoe"))
        if districts:
            return redirect(reverse("dashboard") + "?" + urlencode({
                "amphoe": districts[0], "plan": pk, "demo_continue": "1",
            }))
        return redirect("dashboard_plan_document", pk=pk)
    if action == "approve":
        if draft.status == STATUS.APPROVED:
            return redirect("dashboard_plan_document", pk=pk)
        if not _ready_to_publish(draft):
            return HttpResponse("ร่างนี้ยังไม่มีผลคำนวณที่พร้อมเผยแพร่", status=409)
        if _plans(assignment).filter(district=draft.district).exclude(pk=pk).filter(approved_at__gte=draft.cutoff_at).exists():
            return HttpResponse("มีแผนที่อนุมัติหลังร่างนี้ กรุณาสร้างร่างใหม่จากข้อมูลล่าสุด", status=409)
        try:
            with transaction.atomic():
                locked = ResourcePlanDraft.objects.select_for_update().get(pk=pk)
                if locked.status == STATUS.APPROVED:
                    return redirect("dashboard_plan_document", pk=pk)
                if locked.status != STATUS.DRAFT:
                    return HttpResponse("สถานะแผนเปลี่ยนไปแล้ว", status=409)
                apply_stock_transfer(locked)
                changed = _plans(assignment).filter(pk=pk, status=STATUS.DRAFT).update(
                    status=STATUS.APPROVED, approved_by=request.user, approved_at=timezone.now(),
                )
        except StockChanged:
            return HttpResponse("สต็อกเปลี่ยนหลังสร้างร่าง กรุณาร่างใหม่", status=409)
        except IntegrityError:
            return HttpResponse("มีแผนที่อนุมัติอยู่แล้ว กรุณาปิดแผนเดิมก่อน", status=409)
    elif action == "close":
        changed = _plans(assignment).filter(pk=pk, status=STATUS.APPROVED).update(status=STATUS.CLOSED)
    else:
        return HttpResponse("ไม่พบคำสั่งนี้", status=400)
    if not changed:
        return HttpResponse("สถานะแผนเปลี่ยนไปแล้ว กรุณาเปิดเอกสารอีกครั้ง", status=409)
    return redirect("dashboard_plan_document", pk=pk)
