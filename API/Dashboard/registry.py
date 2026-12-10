"""Navigation metadata for the human dashboard."""

from django.urls import reverse

from Knowledge.models import Document, MethodologyProposal
from Parameter.models import Parameter
from Target.models import EvidenceArtifact, Target, Vulnerability
from Workspace.models import Engagement, EngagementEvent
from VihIntegration.repository import dashboard_feed_count


DASHBOARD_MODULES = (
    {
        "key": "engagements",
        "title": "ارزیابی‌ها",
        "description": "ماموریت‌ها، محدودهٔ مجاز و روند اجرای متدولوژی",
        "icon": "engagements",
        "count": lambda workspace: Engagement.objects.filter(workspace=workspace).count(),
    },
    {
        "key": "targets",
        "title": "تارگت‌ها",
        "description": "دارایی‌های قابل استفاده در ارزیابی‌های مختلف",
        "icon": "targets",
        "count": lambda workspace: Target.objects.filter(workspace=workspace).count(),
    },
    {
        "key": "findings",
        "title": "یافته‌ها",
        "description": "آسیب‌پذیری‌ها و چرخهٔ اعتبارسنجی آن‌ها",
        "icon": "findings",
        "count": lambda workspace: Vulnerability.objects.filter(
            engagement__workspace=workspace,
            primary_target__workspace=workspace,
        ).count(),
    },
    {
        "key": "parameters",
        "title": "پارامترها",
        "description": "ورودی‌های ارزشمند برای آزمون‌های بعدی",
        "icon": "parameters",
        "count": lambda workspace: Parameter.objects.filter(workspace=workspace).count(),
    },
    {
        "key": "artifacts",
        "title": "مدارک",
        "description": "شواهد، PoCها و فایل‌های خصوصی ارزیابی",
        "icon": "artifacts",
        "count": lambda workspace: EvidenceArtifact.objects.filter(workspace=workspace).count(),
    },
    {
        "key": "knowledge",
        "title": "دانش و مستندات",
        "description": "یادداشت‌ها و گزارش‌های قابل جست‌وجو",
        "icon": "knowledge",
        "count": lambda workspace: Document.objects.filter(workspace=workspace).count(),
    },
    {
        "key": "activity",
        "title": "فعالیت‌ها",
        "description": "تصمیم‌ها، تغییرات محدوده و رد فعالیت ایجنت‌ها",
        "icon": "activity",
        "count": lambda workspace: EngagementEvent.objects.filter(
            engagement__workspace=workspace
        ).count(),
    },
    {
        "key": "vih",
        "title": "هوش تهدید VIH",
        "description": "فیدهای امنیتی و بازیابی دانش با استناد",
        "icon": "vih",
        "count": lambda workspace: dashboard_feed_count(),
    },
    {
        "key": "methodology",
        "title": "بازبینی متدولوژی",
        "description": "پیشنهادهای ایجنت با استناد و تأیید انسانی",
        "icon": "methodology",
        "count": lambda workspace: MethodologyProposal.objects.filter(
            workspace=workspace,
            status=MethodologyProposal.Status.PENDING,
        ).count(),
    },
)


def get_dashboard_modules(workspace):
    return [
        {
            **{name: item[name] for name in ("key", "title", "description", "icon")},
            "url": reverse("dashboard-module", args=[item["key"]]),
            "count": item["count"](workspace),
        }
        for item in DASHBOARD_MODULES
    ]
