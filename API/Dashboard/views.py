"""Human-facing, workspace-scoped browser UI for TAPRepo."""

import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from Knowledge.models import Document, MethodologyProposal
from Knowledge.services import create_document, publish_accepted_methodology_proposal, update_document
from Parameter.models import Parameter, Site as ParameterSite, Type as ParameterType
from Target.models import (
    EngagementTarget,
    EvidenceArtifact,
    FindingType,
    Target,
    Vulnerability,
)
from Target.serializers import EvidenceArtifactSerializer
from Workspace.models import Engagement, EngagementEvent, WorkspaceMembership
from Workspace.services import resolve_membership

from .forms import (
    ArtifactForm,
    DocumentForm,
    EngagementForm,
    EventForm,
    FindingForm,
    ParameterForm,
    ScopeLinkForm,
    TargetForm,
)
from .registry import get_dashboard_modules
from .rendering import render_dashboard_markdown
from VihIntegration.repository import (
    PAGE_SIZE as VIH_PAGE_SIZE,
    VihInvalidQuery,
    VihStoreError,
    get_summary as get_vih_summary,
    list_feed as list_vih_feed,
    search_rag as search_vih_rag,
)


WORKSPACE_SESSION_KEY = "taprepo_dashboard_workspace"
ENGAGEMENT_STATUS = {
    "planned": "برنامه‌ریزی‌شده", "active": "فعال", "paused": "متوقف‌شده",
    "completed": "تکمیل‌شده", "archived": "بایگانی‌شده",
}
SCOPE_STATUS = {
    "pending_review": "در انتظار بررسی", "in_scope": "داخل محدوده",
    "out_of_scope": "خارج از محدوده", "excluded": "مستثنا",
}
FINDING_STATUS = {
    "new": "جدید", "triaged": "بررسی‌شده", "confirmed": "تأییدشده",
    "duplicate": "تکراری", "accepted_risk": "ریسک پذیرفته‌شده",
    "fixed": "اصلاح‌شده", "closed": "بسته‌شده",
}
SEVERITY = {"info": "اطلاعاتی", "low": "کم", "medium": "متوسط", "high": "زیاد", "critical": "بحرانی"}
EVENT_KIND = {"note": "یادداشت", "phase": "تغییر مرحله", "status": "تغییر وضعیت", "decision": "تصمیم", "scope": "تغییر محدوده", "agent_action": "فعالیت ایجنت"}
ARTIFACT_KIND = {"recon": "شناسایی", "evidence": "مدرک", "poc": "اثبات مفهوم", "report": "گزارش", "request_response": "درخواست و پاسخ", "script": "اسکریپت", "scope": "محدوده", "state": "وضعیت", "other": "سایر"}


def _memberships(request):
    return list(
        WorkspaceMembership.objects.filter(
            user=request.user, workspace__is_quarantined=False,
        ).select_related("workspace").order_by("workspace__name", "workspace_id")
    )


def _selected_membership(request):
    memberships = _memberships(request)
    if not memberships:
        membership = resolve_membership(request)
        memberships = [membership]
    else:
        selected = request.GET.get("workspace")
        if selected is not None:
            membership = next((item for item in memberships if str(item.workspace_id) == selected), None)
            if membership is None:
                raise PermissionDenied("Workspace access is not available.")
        else:
            saved = request.session.get(WORKSPACE_SESSION_KEY)
            membership = next((item for item in memberships if item.workspace_id == saved), None)
            if membership is None and len(memberships) == 1:
                membership = memberships[0]
            if membership is None:
                return None, memberships
    if request.session.get(WORKSPACE_SESSION_KEY) != membership.workspace_id:
        request.session[WORKSPACE_SESSION_KEY] = membership.workspace_id
    return membership, memberships


def _base_context(request, active_module="home"):
    membership, memberships = _selected_membership(request)
    if membership is None:
        return None
    workspace = membership.workspace
    return {
        "workspace": workspace,
        "membership": membership,
        "memberships": memberships,
        "modules": get_dashboard_modules(workspace),
        "active_module": active_module,
        "page_title": "نمای کلی" if active_module == "home" else "فضای کاری",
        "can_edit": membership.role in {WorkspaceMembership.Role.EDITOR, WorkspaceMembership.Role.ADMIN},
    }


def _context_or_picker(request, active_module):
    context = _base_context(request, active_module)
    return context if context is not None else redirect("dashboard-workspaces")


def _require_editor(context):
    if not context["can_edit"]:
        raise PermissionDenied("Editor access is required.")


def _module(context, key):
    descriptor = next((item for item in context["modules"] if item["key"] == key), None)
    if descriptor is None:
        raise Http404("Unknown dashboard module")
    return descriptor


def _detail_url(module, pk):
    return reverse("dashboard-detail", args=[module, pk])


def _when(value):
    return timezone.localtime(value).strftime("%Y-%m-%d · %H:%M") if value else ""


def _item(title, subtitle, module, pk, *, eyebrow="", badge="", tone="neutral", meta=None, action_url="", action_label=""):
    return {
        "title": title or "بدون عنوان",
        "subtitle": subtitle or "",
        "url": _detail_url(module, pk),
        "eyebrow": eyebrow,
        "badge": badge,
        "tone": tone,
        "meta": meta or [],
        "action_url": action_url,
        "action_label": action_label,
    }


def _item_for(module, obj):
    if module == "engagements":
        return _item(obj.title, obj.current_phase or "مرحله مشخص نشده", module, obj.pk,
                     eyebrow=f"ENGAGEMENT / {obj.pk}", badge=ENGAGEMENT_STATUS.get(obj.status, obj.status),
                     tone={"active": "success", "paused": "warning", "completed": "info"}.get(obj.status, "neutral"),
                     meta=[obj.methodology_key or "متدولوژی ثبت نشده", _when(obj.updated_at)])
    if module == "targets":
        return _item(obj.name or obj.address, obj.address, module, obj.pk,
                     eyebrow=f"TARGET / {obj.pk}", badge="دارایی", tone="info",
                     meta=[f"{obj.engagement_links.count()} ارزیابی"])
    if module == "parameters":
        return _item(obj.name, "، ".join(t.name for t in obj.type.all()) or "نوع ثبت نشده", module, obj.pk,
                     eyebrow=f"PARAMETER / {obj.pk}", badge=f"× {obj.count}", tone="violet",
                     meta=[s.address for s in obj.site.all() if s.workspace_id == obj.workspace_id][:3])
    if module == "findings":
        return _item(obj.name, f"{obj.primary_target.address} · {obj.engagement.title}", module, obj.pk,
                     eyebrow=f"FINDING / {obj.pk}", badge=SEVERITY.get(obj.severity, "بدون شدت"),
                     tone={"critical": "critical", "high": "danger", "medium": "warning", "low": "info"}.get(obj.severity, "neutral"),
                     meta=[FINDING_STATUS.get(obj.status, obj.status), _when(obj.updated_at)])
    if module == "artifacts":
        subtitle = obj.original_filename
        if obj.storage_mode == EvidenceArtifact.StorageMode.LOCAL:
            subtitle = f"فقط محلی · {obj.local_root}/{obj.local_path}"
        return _item(obj.title, subtitle, module, obj.pk,
                     eyebrow=f"ARTIFACT / {obj.pk}",
                     badge=("محلی · " if obj.storage_mode == EvidenceArtifact.StorageMode.LOCAL else "") + ARTIFACT_KIND.get(obj.kind, obj.kind),
                     tone="violet", meta=[obj.engagement.title if obj.engagement else "بدون ارزیابی", _when(obj.created_at)])
    if module == "knowledge":
        return _item(obj.title, obj.source_label or (obj.engagement.title if obj.engagement else "دانش عمومی"), module, obj.pk,
                     eyebrow=f"DOCUMENT / {obj.pk}", badge="گزارش" if obj.source_type == "report" else "یادداشت",
                     tone="info", meta=[f"نسخهٔ {obj.current_revision}", _when(obj.updated_at)])
    if module == "activity":
        return _item(obj.summary, obj.engagement.title, module, obj.pk,
                     eyebrow=f"EVENT / {obj.pk}", badge=EVENT_KIND.get(obj.kind, obj.kind),
                     tone="neutral", meta=[_when(obj.created_at)])
    raise Http404("Unknown dashboard module")


def _queryset(module, workspace, query=""):
    if module == "engagements":
        rows = Engagement.objects.filter(workspace=workspace).order_by("-updated_at", "-id")
        if query:
            rows = rows.filter(Q(title__icontains=query) | Q(methodology_key__icontains=query) | Q(current_phase__icontains=query))
    elif module == "targets":
        rows = Target.objects.filter(workspace=workspace).order_by("-id")
        if query:
            rows = rows.filter(Q(name__icontains=query) | Q(address__icontains=query))
    elif module == "parameters":
        rows = Parameter.objects.filter(workspace=workspace).prefetch_related("type", "site").order_by("-id")
        if query:
            rows = rows.filter(Q(name__icontains=query) | Q(type__name__icontains=query) | Q(site__address__icontains=query)).distinct()
    elif module == "findings":
        rows = Vulnerability.objects.filter(engagement__workspace=workspace, primary_target__workspace=workspace).select_related("engagement", "primary_target").order_by("-updated_at", "-id")
        if query:
            rows = rows.filter(Q(name__icontains=query) | Q(attack_vector__icontains=query) | Q(primary_target__address__icontains=query))
    elif module == "artifacts":
        rows = EvidenceArtifact.objects.filter(workspace=workspace).select_related("engagement", "target").order_by("-created_at", "-id")
        if query:
            rows = rows.filter(
                Q(title__icontains=query)
                | Q(original_filename__icontains=query)
                | Q(local_path__icontains=query)
            )
    elif module == "knowledge":
        rows = Document.objects.filter(workspace=workspace).select_related("engagement", "target").order_by("-updated_at", "-id")
        if query:
            rows = rows.filter(Q(title__icontains=query) | Q(source_label__icontains=query))
    elif module == "activity":
        rows = EngagementEvent.objects.filter(engagement__workspace=workspace).select_related("engagement", "created_by").order_by("-created_at", "-id")
        if query:
            rows = rows.filter(Q(summary__icontains=query) | Q(engagement__title__icontains=query))
    else:
        raise Http404("Unknown dashboard module")
    return rows


@login_required
def workspace_picker(request):
    memberships = _memberships(request)
    if not memberships:
        resolve_membership(request)
        return redirect("dashboard-home")
    selected = request.GET.get("workspace")
    if selected is not None:
        membership = next((item for item in memberships if str(item.workspace_id) == selected), None)
        if membership is None:
            raise PermissionDenied("Workspace access is not available.")
        request.session[WORKSPACE_SESSION_KEY] = membership.workspace_id
        return redirect("dashboard-home")
    return render(request, "dashboard/workspace_picker.html", {"memberships": memberships, "page_title": "انتخاب فضای کاری"})


@login_required
def dashboard(request):
    context = _context_or_picker(request, "home")
    if not isinstance(context, dict):
        return context
    workspace = context["workspace"]
    engagements = Engagement.objects.filter(workspace=workspace)
    findings = Vulnerability.objects.filter(engagement__workspace=workspace, primary_target__workspace=workspace)
    context.update({
        "recent_engagements": engagements.order_by("-updated_at", "-id")[:6],
        "recent_findings": findings.select_related("engagement", "primary_target").order_by("-updated_at", "-id")[:6],
        "recent_targets": Target.objects.filter(workspace=workspace).order_by("-id")[:6],
        "recent_events": EngagementEvent.objects.filter(engagement__workspace=workspace).select_related("engagement")[:6],
        "active_count": engagements.filter(status=Engagement.Status.ACTIVE).count(),
        "in_scope_count": EngagementTarget.objects.filter(engagement__workspace=workspace, scope_status=EngagementTarget.ScopeStatus.IN_SCOPE).count(),
        "open_findings_count": findings.filter(status__in=(Vulnerability.Status.NEW, Vulnerability.Status.TRIAGED, Vulnerability.Status.CONFIRMED)).count(),
        "spotlight": engagements.filter(status=Engagement.Status.ACTIVE).order_by("-updated_at", "-id").first(),
    })
    return render(request, "dashboard/home.html", context)


@login_required
def module_list(request, module):
    context = _context_or_picker(request, module)
    if not isinstance(context, dict):
        return context
    descriptor = _module(context, module)
    if module == "vih":
        return _vih_dashboard_module(request, context, descriptor)
    if module == "methodology":
        return _methodology_proposals(request, context, descriptor)
    query = request.GET.get("q", "").strip()[:100]
    page = Paginator(_queryset(module, context["workspace"], query), 20).get_page(request.GET.get("page"))
    context.update({
        "module": descriptor,
        "page_title": descriptor["title"],
        "items": [_item_for(module, item) for item in page.object_list],
        "page_obj": page,
        "q": query,
        "create_url": reverse("dashboard-create", args=[module]) if context["can_edit"] else "",
    })
    return render(request, "dashboard/module.html", context)


def _vih_dashboard_module(request, context, descriptor):
    active_view = request.GET.get("view", "posts")
    if active_view not in {"tweets", "posts", "rag"}:
        active_view = "posts"
    query = request.GET.get("q", "")
    summary = get_vih_summary()
    store_key = "rag" if active_view == "rag" else "feed"
    store_status = summary[store_key]
    results = []
    query_error = ""
    page_obj = None
    result_count = 0

    if store_status.get("available"):
        try:
            if active_view == "rag":
                if query.strip():
                    results = search_vih_rag(query, limit=5)
                    result_count = len(results)
            else:
                try:
                    requested_page = int(request.GET.get("page", "1"))
                except (TypeError, ValueError):
                    requested_page = 1
                requested_page = max(requested_page, 1)
                offset = (requested_page - 1) * VIH_PAGE_SIZE
                page_data = list_vih_feed(
                    active_view,
                    query=query,
                    limit=VIH_PAGE_SIZE,
                    offset=offset,
                )
                result_count = page_data["count"]
                page_obj = Paginator(range(result_count), VIH_PAGE_SIZE).get_page(requested_page)
                if page_obj.number != requested_page:
                    offset = (page_obj.number - 1) * VIH_PAGE_SIZE
                    page_data = list_vih_feed(
                        active_view,
                        query=query,
                        limit=VIH_PAGE_SIZE,
                        offset=offset,
                    )
                results = page_data["results"]
        except VihInvalidQuery as exc:
            query_error = str(exc)
        except VihStoreError:
            store_status = {"configured": True, "available": False}

    context.update({
        "module": descriptor,
        "page_title": descriptor["title"],
        "vih_summary": summary,
        "vih_store_status": store_status,
        "vih_active_view": active_view,
        "vih_query": query,
        "vih_results": results,
        "vih_result_count": result_count,
        "vih_page_obj": page_obj,
        "vih_query_error": query_error,
    })
    return render(request, "dashboard/vih.html", context)


def _methodology_proposals(request, context, descriptor):
    workspace = context["workspace"]
    if request.method == "POST":
        if context["membership"].role != WorkspaceMembership.Role.ADMIN:
            raise PermissionDenied("Workspace administrator access is required to review methodology proposals.")
        proposal_id = request.POST.get("proposal_id")
        decision = request.POST.get("decision")
        if decision not in {MethodologyProposal.Status.ACCEPTED, MethodologyProposal.Status.REJECTED}:
            messages.error(request, "تصمیم بازبینی معتبر نیست.")
            return redirect("dashboard-module", module="methodology")
        with transaction.atomic():
            proposal = get_object_or_404(
                MethodologyProposal.objects.select_for_update(),
                pk=proposal_id,
                workspace=workspace,
            )
            if proposal.status != MethodologyProposal.Status.PENDING:
                messages.warning(request, "این پیشنهاد قبلاً بازبینی شده است.")
                return redirect("dashboard-module", module="methodology")
            proposal.status = decision
            proposal.review_note = request.POST.get("review_note", "")[:4000]
            proposal.reviewed_by = request.user
            proposal.reviewed_at = timezone.now()
            proposal.save(update_fields=("status", "review_note", "reviewed_by", "reviewed_at", "updated_at"))
            if proposal.status == MethodologyProposal.Status.ACCEPTED:
                publish_accepted_methodology_proposal(proposal)
            if proposal.engagement_id:
                EngagementEvent.objects.create(
                    engagement=proposal.engagement,
                    kind=EngagementEvent.Kind.DECISION,
                    summary=f"Methodology proposal {proposal.pk} {proposal.status}.",
                    details={
                        "methodology_proposal_id": proposal.pk,
                        "accepted_document_id": proposal.accepted_document_id,
                        "review_note": proposal.review_note,
                    },
                    created_by=request.user,
                )
        messages.success(request, "وضعیت پیشنهاد متدولوژی ثبت شد.")
        return redirect("dashboard-module", module="methodology")

    status_filter = request.GET.get("status", MethodologyProposal.Status.PENDING)
    if status_filter not in {"all", *MethodologyProposal.Status.values}:
        status_filter = MethodologyProposal.Status.PENDING
    proposals = MethodologyProposal.objects.filter(workspace=workspace).select_related(
        "engagement", "target", "created_by", "reviewed_by"
    )
    if status_filter != "all":
        proposals = proposals.filter(status=status_filter)
    context.update({
        "module": descriptor,
        "page_title": descriptor["title"],
        "proposal_status_filter": status_filter,
        "proposals": proposals[:100],
        "can_review_methodology": context["membership"].role == WorkspaceMembership.Role.ADMIN,
    })
    return render(request, "dashboard/methodology.html", context)


def _field(label, value, url=""):
    return {"label": label, "value": "—" if value is None or value == "" else str(value), "url": url}


def _section(title, items, *, action_url="", action_label=""):
    return {"title": title, "items": items, "action_url": action_url, "action_label": action_label}


def _action(label, url, *, primary=False):
    return {"label": label, "url": url, "primary": primary}


@login_required
def module_detail(request, module, pk):
    context = _context_or_picker(request, module)
    if not isinstance(context, dict):
        return context
    descriptor = _module(context, module)
    workspace = context["workspace"]
    obj = get_object_or_404(_queryset(module, workspace), pk=pk)
    fields, sections, actions = [], [], []
    body = ""
    body_preformatted = False
    detail = _item_for(module, obj)

    if module == "engagements":
        fields = [
            _field("وضعیت", ENGAGEMENT_STATUS.get(obj.status, obj.status)),
            _field("مرحلهٔ فعلی", obj.current_phase),
            _field("متدولوژی", obj.methodology_key),
            _field("نسخه", obj.methodology_version),
            _field("مرجع مجوز", obj.authorization_reference),
            _field("تاریخ شروع", obj.start_date),
            _field("تاریخ پایان", obj.end_date),
            _field("آخرین تغییر", _when(obj.updated_at)),
        ]
        body = obj.rules_of_engagement or ""
        links = EngagementTarget.objects.filter(engagement=obj, target__workspace=workspace).select_related("target")[:20]
        target_items = []
        for link in links:
            target_items.append(_item(
                link.target.name or link.target.address, link.target.address, "targets", link.target_id,
                eyebrow=f"TARGET / {link.target_id}",
                badge=SCOPE_STATUS.get(link.scope_status, link.scope_status),
                tone={"in_scope": "success", "pending_review": "warning", "out_of_scope": "neutral", "excluded": "danger"}.get(link.scope_status, "neutral"),
                meta=[link.scope_notes] if link.scope_notes else [],
                action_url=reverse("dashboard-scope-edit", args=[obj.pk, link.pk]) if context["can_edit"] else "",
                action_label="تغییر محدوده",
            ))
        sections = [
            _section("تارگت‌ها و محدوده", target_items,
                     action_url=reverse("dashboard-scope-create", args=[obj.pk]) if context["can_edit"] else "",
                     action_label="افزودن تارگت"),
            _section("یافته‌ها", [_item_for("findings", row) for row in Vulnerability.objects.filter(
                engagement=obj, primary_target__workspace=workspace,
            ).select_related("engagement", "primary_target").order_by("-updated_at", "-id")[:8]]),
            _section("مستندات", [_item_for("knowledge", row) for row in Document.objects.filter(
                workspace=workspace, engagement=obj,
            ).select_related("engagement", "target").order_by("-updated_at", "-id")[:8]]),
            _section("مدارک", [_item_for("artifacts", row) for row in EvidenceArtifact.objects.filter(
                workspace=workspace, engagement=obj,
            ).select_related("engagement", "target").order_by("-created_at", "-id")[:8]]),
            _section("فعالیت‌های اخیر", [_item_for("activity", row) for row in EngagementEvent.objects.filter(
                engagement=obj,
            ).select_related("engagement").order_by("-created_at", "-id")[:8]]),
        ]
        if context["can_edit"]:
            actions = [
                _action("ویرایش ارزیابی", reverse("dashboard-edit", args=[module, pk]), primary=True),
                _action("ثبت یافته", reverse("dashboard-create", args=["findings"]) + f"?engagement={pk}"),
                _action("افزودن مدرک", reverse("dashboard-create", args=["artifacts"]) + f"?engagement={pk}"),
                _action("ثبت رویداد", reverse("dashboard-create", args=["activity"]) + f"?engagement={pk}"),
            ]
    elif module == "targets":
        fields = [
            _field("نشانی", obj.address),
            _field("نام", obj.name),
            _field("پشت CDN", "بله" if obj.behind_cdn else "خیر" if obj.behind_cdn is False else "نامشخص"),
            _field("زیردامنه‌ها", "، ".join(row.address for row in obj.subdomains.all()[:15])),
            _field("IPها", "، ".join(row.ip for row in obj.ips.all()[:15])),
        ]
        links = EngagementTarget.objects.filter(target=obj, engagement__workspace=workspace).select_related("engagement")[:20]
        engagement_items = []
        for link in links:
            entry = _item_for("engagements", link.engagement)
            entry["badge"] = SCOPE_STATUS.get(link.scope_status, link.scope_status)
            entry["action_url"] = reverse("dashboard-scope-edit", args=[link.engagement_id, link.pk]) if context["can_edit"] else ""
            entry["action_label"] = "تغییر محدوده"
            engagement_items.append(entry)
        sections = [
            _section("ارزیابی‌ها", engagement_items),
            _section("یافته‌ها", [_item_for("findings", row) for row in Vulnerability.objects.filter(
                primary_target=obj, engagement__workspace=workspace,
            ).select_related("engagement", "primary_target").order_by("-updated_at", "-id")[:8]]),
            _section("مستندات", [_item_for("knowledge", row) for row in Document.objects.filter(
                workspace=workspace, target=obj,
            ).select_related("engagement", "target").order_by("-updated_at", "-id")[:8]]),
            _section("مدارک", [_item_for("artifacts", row) for row in EvidenceArtifact.objects.filter(
                workspace=workspace, target=obj,
            ).select_related("engagement", "target").order_by("-created_at", "-id")[:8]]),
        ]
        if context["can_edit"]:
            actions = [
                _action("ویرایش تارگت", reverse("dashboard-edit", args=[module, pk]), primary=True),
                _action("ثبت یافته", reverse("dashboard-create", args=["findings"]) + f"?primary_target={pk}"),
            ]
    elif module == "parameters":
        fields = [
            _field("نام پارامتر", obj.name),
            _field("نوع حمله", "، ".join(row.name for row in obj.type.all())),
            _field("سایت‌ها", "، ".join(row.address for row in obj.site.filter(workspace=workspace))),
            _field("تعداد ثبت", obj.count),
        ]
        if context["can_edit"]:
            actions = [_action("ویرایش پارامتر", reverse("dashboard-edit", args=[module, pk]), primary=True)]
    elif module == "findings":
        fields = [
            _field("ارزیابی", obj.engagement.title, _detail_url("engagements", obj.engagement_id)),
            _field("تارگت", obj.primary_target.address, _detail_url("targets", obj.primary_target_id)),
            _field("وضعیت", FINDING_STATUS.get(obj.status, obj.status)),
            _field("شدت", SEVERITY.get(obj.severity, "مشخص نشده")),
            _field("بردار حمله", obj.attack_vector),
            _field("اطمینان", obj.confidence),
            _field("CVSS", obj.cvss),
            _field("راهکار اصلاح", obj.remediation),
            _field("آخرین تغییر", _when(obj.updated_at)),
        ]
        body = obj.description or obj.write_up or ""
        sections = [
            _section("مدارک", [_item_for("artifacts", row) for row in EvidenceArtifact.objects.filter(
                workspace=workspace, finding=obj,
            ).select_related("engagement", "target").order_by("-created_at", "-id")[:8]]),
            _section("مستندات", [_item_for("knowledge", row) for row in Document.objects.filter(
                workspace=workspace, finding=obj,
            ).select_related("engagement", "target").order_by("-updated_at", "-id")[:8]]),
        ]
        if context["can_edit"]:
            actions = [
                _action("ویرایش یافته", reverse("dashboard-edit", args=[module, pk]), primary=True),
                _action("افزودن مدرک", reverse("dashboard-create", args=["artifacts"]) + f"?finding={pk}"),
                _action("ثبت یادداشت", reverse("dashboard-create", args=["knowledge"]) + f"?finding={pk}"),
            ]
    elif module == "artifacts":
        fields = [
            _field("نام فایل", obj.original_filename),
            _field("نوع", ARTIFACT_KIND.get(obj.kind, obj.kind)),
            _field("حساسیت", obj.get_sensitivity_display()),
            _field("اندازه", f"{obj.size_bytes:,} بایت"),
            _field("SHA-256", obj.sha256),
            _field("محل نگهداری", "فقط محلی روی دستگاه" if obj.storage_mode == EvidenceArtifact.StorageMode.LOCAL else "فضای خصوصی TAPRepo"),
            _field("دستگاه محلی", obj.machine_label if obj.storage_mode == EvidenceArtifact.StorageMode.LOCAL else ""),
            _field("مسیر محلی", f"{obj.local_root}/{obj.local_path}" if obj.storage_mode == EvidenceArtifact.StorageMode.LOCAL else ""),
            _field("ارزیابی", obj.engagement.title if obj.engagement else "", _detail_url("engagements", obj.engagement_id) if obj.engagement_id else ""),
            _field("تارگت", obj.target.address if obj.target else "", _detail_url("targets", obj.target_id) if obj.target_id else ""),
            _field("یافته", obj.finding.name if obj.finding else "", _detail_url("findings", obj.finding_id) if obj.finding_id else ""),
            _field("زمان ثبت", _when(obj.created_at)),
        ]
        actions = (
            []
            if obj.storage_mode == EvidenceArtifact.StorageMode.LOCAL
            else [_action("دانلود فایل", reverse("dashboard-artifact-download", args=[pk]), primary=True)]
        )
    elif module == "knowledge":
        revision = obj.revisions.filter(number=obj.current_revision).only("content").first()
        body = revision.content if revision else ""
        fields = [
            _field("نوع", "گزارش" if obj.source_type == "report" else "یادداشت"),
            _field("منبع", obj.source_label),
            _field("نسخه", obj.current_revision),
            _field("ارزیابی", obj.engagement.title if obj.engagement else "", _detail_url("engagements", obj.engagement_id) if obj.engagement_id else ""),
            _field("تارگت", obj.target.address if obj.target else "", _detail_url("targets", obj.target_id) if obj.target_id else ""),
            _field("یافته", obj.finding.name if obj.finding else "", _detail_url("findings", obj.finding_id) if obj.finding_id else ""),
            _field("آخرین تغییر", _when(obj.updated_at)),
        ]
        sections = [_section("فایل‌های مرتبط", [_item_for("artifacts", row) for row in EvidenceArtifact.objects.filter(
            workspace=workspace, document=obj,
        ).select_related("engagement", "target").order_by("-created_at", "-id")[:8]])]
        if context["can_edit"]:
            actions = [
                _action("ویرایش سند", reverse("dashboard-edit", args=[module, pk]), primary=True),
                _action("افزودن فایل", reverse("dashboard-create", args=["artifacts"]) + f"?document={pk}"),
            ]
    elif module == "activity":
        fields = [
            _field("نوع", EVENT_KIND.get(obj.kind, obj.kind)),
            _field("ارزیابی", obj.engagement.title, _detail_url("engagements", obj.engagement_id)),
            _field("ثبت‌کننده", obj.created_by.get_username() if obj.created_by else "سیستم"),
            _field("زمان", _when(obj.created_at)),
        ]
        body = json.dumps(obj.details, ensure_ascii=False, indent=2) if obj.details else ""
        body_preformatted = True

    context.update({
        "module": descriptor,
        "page_title": detail["title"],
        "detail_title": detail["title"],
        "detail_eyebrow": detail["eyebrow"],
        "detail_subtitle": detail["subtitle"],
        "detail_badge": detail["badge"],
        "detail_tone": detail["tone"],
        "fields": fields,
        "sections": sections,
        "actions": actions,
        "body": body,
        "body_html": render_dashboard_markdown(body) if not body_preformatted else "",
        "body_preformatted": body_preformatted,
    })
    return render(request, "dashboard/detail.html", context)


FORM_CLASSES = {
    "engagements": EngagementForm,
    "targets": TargetForm,
    "parameters": ParameterForm,
    "findings": FindingForm,
    "artifacts": ArtifactForm,
    "knowledge": DocumentForm,
    "activity": EventForm,
}
FORM_NAMES = {
    "engagements": "ارزیابی", "targets": "تارگت", "parameters": "پارامتر",
    "findings": "یافته", "artifacts": "مدرک", "knowledge": "سند", "activity": "رویداد",
}
IMMUTABLE_MODULES = {"artifacts", "activity"}


def _build_form(module, request, workspace, instance=None):
    form_class = FORM_CLASSES.get(module)
    if form_class is None:
        raise Http404("Unknown dashboard module")
    options = {"workspace": workspace}
    if instance is not None:
        options["instance"] = instance
    elif request.method == "GET":
        options["initial"] = {
            key: request.GET[key]
            for key in ("engagement", "primary_target", "target", "finding", "document")
            if key in request.GET
        }
    return form_class(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
        **options,
    )


@transaction.atomic
def _save_form(module, form, workspace, user, instance=None):
    if module == "engagements":
        previous = None
        if instance is not None:
            previous = Engagement.objects.filter(pk=instance.pk, workspace=workspace).values("status", "current_phase").get()
        engagement = form.save(commit=False)
        engagement.workspace = workspace
        if instance is None:
            engagement.created_by = user
        engagement.save()
        if instance is None:
            EngagementEvent.objects.create(engagement=engagement, kind=EngagementEvent.Kind.NOTE,
                                           summary="ارزیابی از داشبورد ایجاد شد.", created_by=user)
        else:
            if previous["status"] != engagement.status:
                EngagementEvent.objects.create(engagement=engagement, kind=EngagementEvent.Kind.STATUS,
                                               summary=f"وضعیت به {ENGAGEMENT_STATUS.get(engagement.status, engagement.status)} تغییر کرد.", created_by=user)
            if previous["current_phase"] != engagement.current_phase:
                EngagementEvent.objects.create(engagement=engagement, kind=EngagementEvent.Kind.PHASE,
                                               summary=f"مرحلهٔ فعلی به {engagement.current_phase or 'نامشخص'} تغییر کرد.", created_by=user)
        return engagement

    if module == "targets":
        target = form.save(commit=False)
        target.workspace = workspace
        target.save()
        return target

    if module == "findings":
        previous = None
        if instance is not None:
            previous = Vulnerability.objects.filter(pk=instance.pk, engagement__workspace=workspace).values(
                "status", "primary_target_id", "engagement_id"
            ).get()
        finding = form.save(commit=False)
        finding_type, _ = FindingType.objects.get_or_create(name=finding.attack_vector or "Unspecified")
        finding.finding_type = finding_type
        finding.save()
        if previous is not None and previous["primary_target_id"] != finding.primary_target_id:
            Target.objects.get(pk=previous["primary_target_id"], workspace=workspace).vulnerabilities.remove(finding)
        finding.primary_target.vulnerabilities.add(finding)
        if instance is None:
            EngagementEvent.objects.create(
                engagement=finding.engagement, kind=EngagementEvent.Kind.AGENT_ACTION,
                summary=f"یافته ثبت شد: {finding.name}.",
                details={"finding_id": finding.pk, "target_id": finding.primary_target_id}, created_by=user,
            )
        elif previous["status"] != finding.status:
            EngagementEvent.objects.create(
                engagement=finding.engagement, kind=EngagementEvent.Kind.AGENT_ACTION,
                summary=f"وضعیت یافتهٔ {finding.pk} به {FINDING_STATUS.get(finding.status, finding.status)} تغییر کرد.",
                details={"finding_id": finding.pk, "status": finding.status}, created_by=user,
            )
        return finding

    if module == "parameters":
        values = form.cleaned_data
        if instance is None:
            parameter = Parameter.objects.create(workspace=workspace, name=values["name"])
        else:
            parameter = instance
            parameter.name = values["name"]
            parameter.save(update_fields=["name"])
        types = [ParameterType.objects.get_or_create(name=name)[0] for name in values["attack_type"]]
        sites = [ParameterSite.objects.get_or_create(workspace=workspace, address=address)[0] for address in values["site_address"]]
        parameter.type.set(types)
        parameter.site.set(sites)
        return parameter

    if module == "knowledge":
        values = form.cleaned_data
        document_values = {key: values[key] for key in ("title", "content", "source_type", "source_label")}
        if instance is None:
            document = create_document(workspace=workspace, **document_values)
        else:
            update_document(instance, **document_values)
            document = Document.objects.get(pk=instance.pk, workspace=workspace)
        for key in ("engagement", "target", "finding"):
            setattr(document, key, values.get(key))
        document.save(update_fields=["engagement", "target", "finding"])
        return document

    if module == "artifacts":
        values = form.cleaned_data
        data = {
            "title": values.get("title", ""),
            "kind": values["kind"],
            "sensitivity": values["sensitivity"],
            "storage_mode": values["storage_mode"],
            "local_root": values.get("local_root", ""),
            "local_path": values.get("local_path", ""),
            "machine_label": values.get("machine_label", ""),
            "sha256": values.get("sha256", ""),
            "size_bytes": values.get("size_bytes"),
        }
        if values.get("file") is not None:
            data["file"] = values["file"]
        for key in ("engagement", "target", "finding", "document"):
            related = values.get(key)
            data[key] = related.pk if related is not None else None
        serializer = EvidenceArtifactSerializer(data=data, context={"workspace": workspace})
        if not serializer.is_valid():
            for key, errors in serializer.errors.items():
                form.add_error(key if key in form.fields else None, str(errors))
            return None
        artifact = None
        is_new_reference = True
        if values["storage_mode"] == EvidenceArtifact.StorageMode.LOCAL:
            is_new_reference = not EvidenceArtifact.objects.filter(
                workspace=workspace,
                storage_mode=EvidenceArtifact.StorageMode.LOCAL,
                local_root=values.get("local_root", ""),
                local_path=values.get("local_path", ""),
            ).exists()
        try:
            artifact = serializer.save(workspace=workspace, created_by=user)
            if artifact.engagement_id and is_new_reference:
                EngagementEvent.objects.create(
                    engagement=artifact.engagement, kind=EngagementEvent.Kind.AGENT_ACTION,
                    summary=f"مدرک پیوست شد: {artifact.title}.",
                    details={"artifact_id": artifact.pk, "kind": artifact.kind}, created_by=user,
                )
            return artifact
        except Exception:
            if artifact is not None and artifact.file.name:
                artifact.file.storage.delete(artifact.file.name)
            raise

    if module == "activity":
        values = form.cleaned_data
        return EngagementEvent.objects.create(
            engagement=values["engagement"], kind=values["kind"],
            summary=values["summary"], created_by=user,
        )
    raise Http404("Unknown dashboard module")


def _form_view(request, module, pk=None):
    context = _context_or_picker(request, module)
    if not isinstance(context, dict):
        return context
    descriptor = _module(context, module)
    _require_editor(context)
    if pk is not None and module in IMMUTABLE_MODULES:
        raise Http404("This record is append-only")
    instance = get_object_or_404(_queryset(module, context["workspace"]), pk=pk) if pk is not None else None
    form = _build_form(module, request, context["workspace"], instance)
    if request.method == "POST" and form.is_valid():
        try:
            saved = _save_form(module, form, context["workspace"], request.user, instance)
        except (IntegrityError, ValueError) as exc:
            form.add_error(None, f"ذخیره انجام نشد: {exc}")
        else:
            if saved is not None:
                messages.success(request, f"{FORM_NAMES[module]} ذخیره شد.")
                return redirect(_detail_url(module, saved.pk))
    title = f"ویرایش {FORM_NAMES[module]}" if instance is not None else f"ثبت {FORM_NAMES[module]} جدید"
    context.update({
        "module": descriptor,
        "page_title": title,
        "form_title": title,
        "form_subtitle": descriptor["description"],
        "form": form,
        "submit_label": "ذخیرهٔ تغییرات" if instance is not None else "ثبت و ادامه",
        "cancel_url": _detail_url(module, instance.pk) if instance is not None else descriptor["url"],
        "form_enctype": "multipart/form-data" if module == "artifacts" else "",
    })
    return render(request, "dashboard/form.html", context)


@login_required
def module_create(request, module):
    return _form_view(request, module)


@login_required
def module_edit(request, module, pk):
    return _form_view(request, module, pk)


def _scope_form_view(request, engagement_id, link_id=None):
    context = _context_or_picker(request, "engagements")
    if not isinstance(context, dict):
        return context
    _require_editor(context)
    workspace = context["workspace"]
    engagement = get_object_or_404(Engagement, pk=engagement_id, workspace=workspace)
    link = get_object_or_404(EngagementTarget, pk=link_id, engagement=engagement, target__workspace=workspace) if link_id is not None else None
    previous_scope = link.scope_status if link is not None else None
    form = ScopeLinkForm(
        request.POST if request.method == "POST" else None,
        workspace=workspace, engagement=engagement, instance=link,
    )
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                item = form.save(commit=False)
                item.engagement = engagement
                item.save()
                if previous_scope != item.scope_status or link is None:
                    EngagementEvent.objects.create(
                        engagement=engagement, kind=EngagementEvent.Kind.SCOPE,
                        summary=f"محدودهٔ {item.target.address or item.target_id} به {SCOPE_STATUS.get(item.scope_status, item.scope_status)} تغییر کرد.",
                        details={"target_id": item.target_id, "scope_status": item.scope_status}, created_by=request.user,
                    )
        except IntegrityError:
            form.add_error(None, "اتصال این تارگت به ارزیابی قبلاً ثبت شده است.")
        else:
            messages.success(request, "وضعیت محدوده ذخیره شد.")
            return redirect(_detail_url("engagements", engagement.pk))
    title = "ویرایش محدودهٔ تارگت" if link is not None else "افزودن تارگت به ارزیابی"
    context.update({
        "module": _module(context, "engagements"),
        "page_title": title,
        "form_title": title,
        "form_subtitle": engagement.title,
        "form": form,
        "submit_label": "ذخیرهٔ محدوده",
        "cancel_url": _detail_url("engagements", engagement.pk),
        "form_enctype": "",
    })
    return render(request, "dashboard/form.html", context)


@login_required
def scope_create(request, engagement_id):
    return _scope_form_view(request, engagement_id)


@login_required
def scope_edit(request, engagement_id, link_id):
    return _scope_form_view(request, engagement_id, link_id)


@login_required
def artifact_download(request, pk):
    context = _context_or_picker(request, "artifacts")
    if not isinstance(context, dict):
        return context
    artifact = get_object_or_404(EvidenceArtifact, pk=pk, workspace=context["workspace"])
    if artifact.storage_mode == EvidenceArtifact.StorageMode.LOCAL:
        raise Http404("This file is stored only on its registered local device.")
    try:
        file_handle = artifact.file.open("rb")
    except (FileNotFoundError, OSError, ValueError) as exc:
        raise Http404("Private artifact unavailable") from exc
    return FileResponse(
        file_handle, as_attachment=True, filename=artifact.original_filename,
        content_type=artifact.content_type or "application/octet-stream",
    )
