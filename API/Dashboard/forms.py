"""Workspace-scoped forms for the human dashboard.

The API serializers remain the contract for agents. These forms keep browser
choices inside the selected workspace and enforce the same scope boundaries.
Views perform persistence so they can append activity events alongside writes.
"""

from decimal import Decimal
import re

from django import forms

from Knowledge.models import Document
from Parameter.models import Parameter
from Target.models import EngagementTarget, EvidenceArtifact, Target, Vulnerability
from Target.artifact_metadata import (
    LOCAL_ROOT_RE,
    MAX_ARTIFACT_BYTES,
    SHA256_RE,
    normalize_local_path,
)
from Workspace.models import Engagement, EngagementEvent


_ENGAGEMENT_STATUS = {
    "planned": "برنامه‌ریزی‌شده",
    "active": "فعال",
    "paused": "متوقف‌شده",
    "completed": "تکمیل‌شده",
    "archived": "بایگانی‌شده",
}
_SCOPE_STATUS = {
    "pending_review": "در انتظار بررسی",
    "in_scope": "داخل محدوده",
    "out_of_scope": "خارج از محدوده",
    "excluded": "مستثنا",
}
_FINDING_STATUS = {
    "new": "جدید",
    "triaged": "بررسی‌شده",
    "confirmed": "تأییدشده",
    "duplicate": "تکراری",
    "accepted_risk": "ریسک پذیرفته‌شده",
    "fixed": "اصلاح‌شده",
    "closed": "بسته‌شده",
}
_SEVERITY = {
    "info": "اطلاعاتی",
    "low": "کم",
    "medium": "متوسط",
    "high": "زیاد",
    "critical": "بحرانی",
}
_ARTIFACT_KIND = {
    "recon": "شناسایی",
    "evidence": "مدرک",
    "poc": "اثبات مفهوم",
    "report": "گزارش",
    "request_response": "درخواست و پاسخ",
    "script": "اسکریپت",
    "scope": "محدوده",
    "state": "وضعیت ارزیابی",
    "other": "سایر",
}
_ARTIFACT_STORAGE = {
    "upload": "بارگذاری خصوصی در TAPRepo",
    "local": "فقط محلی؛ فایل روی دستگاه می‌ماند",
}
_SENSITIVITY = {
    "restricted": "محدود",
    "confidential": "محرمانه",
    "internal": "داخلی",
}
_EVENT_KIND = {
    "note": "یادداشت",
    "phase": "تغییر مرحله",
    "status": "تغییر وضعیت",
    "decision": "تصمیم",
    "scope": "تغییر محدوده",
    "agent_action": "فعالیت ایجنت",
}


def _localized_choices(enum, labels):
    return [(choice.value, labels.get(choice.value, choice.label)) for choice in enum]


def _entries(value, *, max_length):
    entries = list(dict.fromkeys(part.strip() for part in re.split(r"[,،\n]+", value) if part.strip()))
    if len(entries) > 24:
        raise forms.ValidationError("حداکثر ۲۴ مورد وارد کن.")
    if any(len(part) > max_length for part in entries):
        raise forms.ValidationError(f"هر مورد باید حداکثر {max_length} نویسه داشته باشد.")
    return entries


class EngagementForm(forms.ModelForm):
    class Meta:
        model = Engagement
        fields = (
            "title",
            "status",
            "methodology_key",
            "methodology_version",
            "current_phase",
            "authorization_reference",
            "rules_of_engagement",
            "start_date",
            "end_date",
        )
        labels = {
            "title": "عنوان ارزیابی",
            "status": "وضعیت",
            "methodology_key": "شناسهٔ متدولوژی",
            "methodology_version": "نسخهٔ متدولوژی",
            "current_phase": "مرحلهٔ فعلی",
            "authorization_reference": "مرجع مجوز",
            "rules_of_engagement": "قواعد تعامل",
            "start_date": "تاریخ شروع",
            "end_date": "تاریخ پایان",
        }
        widgets = {
            "rules_of_engagement": forms.Textarea(attrs={"rows": 5}),
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, workspace, **kwargs):
        self.workspace = workspace
        super().__init__(*args, **kwargs)
        if self.instance.pk is None:
            self.instance.workspace = workspace
        self.fields["status"].choices = _localized_choices(Engagement.Status, _ENGAGEMENT_STATUS)
        self.fields["status"].initial = self.instance.status or Engagement.Status.PLANNED
        self.fields["authorization_reference"].help_text = "شناسهٔ مجوز کتبی یا قرارداد این ارزیابی."
        self.fields["current_phase"].help_text = "مثلاً recon، validation یا reporting."

    def clean(self):
        values = super().clean()
        start = values.get("start_date")
        end = values.get("end_date")
        if start is not None and end is not None and end < start:
            self.add_error("end_date", "تاریخ پایان باید بعد از تاریخ شروع باشد.")
        if values.get("status") == Engagement.Status.ACTIVE:
            for key, message in (
                ("authorization_reference", "برای ارزیابی فعال، مرجع مجوز را ثبت کن."),
                ("rules_of_engagement", "برای ارزیابی فعال، قواعد تعامل را ثبت کن."),
                ("methodology_key", "متدولوژی را مشخص کن."),
                ("methodology_version", "نسخهٔ متدولوژی را مشخص کن."),
                ("current_phase", "مرحلهٔ فعلی را مشخص کن."),
            ):
                if not (values.get(key) or "").strip():
                    self.add_error(key, message)
            if self.instance.pk is None:
                self.add_error("status", "ابتدا ارزیابی را بساز، تارگت‌های مجاز را به آن وصل کن و سپس فعالش کن.")
            elif not EngagementTarget.objects.filter(
                engagement=self.instance,
                scope_status=EngagementTarget.ScopeStatus.IN_SCOPE,
            ).exists():
                self.add_error("status", "برای فعال‌کردن ارزیابی، دست‌کم یک تارگت باید داخل محدوده باشد.")
        return values


class TargetForm(forms.ModelForm):
    address = forms.CharField(label="نشانی تارگت", max_length=512, strip=True)

    class Meta:
        model = Target
        fields = ("address", "name", "behind_cdn")
        labels = {"name": "نام", "behind_cdn": "پشت CDN"}

    def __init__(self, *args, workspace, **kwargs):
        self.workspace = workspace
        super().__init__(*args, **kwargs)
        if self.instance.pk is None:
            self.instance.workspace = workspace
        self.fields["address"].help_text = "دامنه، زیردامنه یا نشانی‌ای که در فهرست تارگت‌ها نگه می‌داری."

    def clean_address(self):
        value = self.cleaned_data["address"].strip()
        if Target.objects.filter(workspace=self.workspace, address=value).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("این نشانی در فضای کاری فعلی ثبت شده است.")
        return value


class ScopeLinkForm(forms.ModelForm):
    class Meta:
        model = EngagementTarget
        fields = ("target", "scope_status", "authorization_reference", "scope_notes")
        labels = {
            "target": "تارگت",
            "scope_status": "وضعیت محدوده",
            "authorization_reference": "مرجع مجوز این تارگت",
            "scope_notes": "یادداشت محدوده",
        }
        widgets = {"scope_notes": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, workspace, engagement, **kwargs):
        self.workspace = workspace
        self.engagement = engagement
        if engagement.workspace_id != workspace.pk:
            raise ValueError("Engagement does not belong to this workspace")
        super().__init__(*args, **kwargs)
        if self.instance.pk is None:
            self.instance.engagement = engagement
        elif self.instance.engagement_id != engagement.pk:
            raise ValueError("Scope link does not belong to this engagement")
        self.fields["target"].queryset = Target.objects.filter(workspace=workspace).order_by("address", "pk")
        if self.instance.pk:
            self.fields["target"].disabled = True
        self.fields["scope_status"].choices = _localized_choices(EngagementTarget.ScopeStatus, _SCOPE_STATUS)
        self.fields["scope_status"].initial = self.instance.scope_status or EngagementTarget.ScopeStatus.PENDING_REVIEW

    def clean(self):
        values = super().clean()
        target = values.get("target")
        scope_status = values.get("scope_status")
        if target is not None:
            if target.workspace_id != self.workspace.pk:
                self.add_error("target", "تارگت باید در همین فضای کاری باشد.")
            elif EngagementTarget.objects.filter(engagement=self.engagement, target=target).exclude(pk=self.instance.pk).exists():
                self.add_error("target", "این تارگت قبلاً به ارزیابی وصل شده است.")
        if (
            self.instance.pk
            and self.engagement.status == Engagement.Status.ACTIVE
            and self.instance.scope_status == EngagementTarget.ScopeStatus.IN_SCOPE
            and scope_status != EngagementTarget.ScopeStatus.IN_SCOPE
            and not EngagementTarget.objects.filter(
                engagement=self.engagement,
                scope_status=EngagementTarget.ScopeStatus.IN_SCOPE,
            ).exclude(pk=self.instance.pk).exists()
        ):
            self.add_error("scope_status", "ارزیابی فعال باید دست‌کم یک تارگت داخل محدوده داشته باشد.")
        return values


class FindingForm(forms.ModelForm):
    name = forms.CharField(label="عنوان یافته", max_length=255, strip=True)
    attack_vector = forms.CharField(label="دسته یا بردار حمله", max_length=100, strip=True)
    confidence = forms.DecimalField(
        label="میزان اطمینان (۰ تا ۱)",
        max_digits=4,
        decimal_places=3,
        min_value=Decimal("0"),
        max_value=Decimal("1"),
        required=False,
    )

    class Meta:
        model = Vulnerability
        fields = (
            "engagement",
            "primary_target",
            "name",
            "attack_vector",
            "description",
            "status",
            "severity",
            "confidence",
            "cvss",
            "remediation",
            "write_up",
            "report",
        )
        labels = {
            "engagement": "ارزیابی",
            "primary_target": "تارگت",
            "description": "شرح یافته",
            "status": "وضعیت",
            "severity": "شدت",
            "cvss": "امتیاز CVSS",
            "remediation": "راهکار اصلاح",
            "write_up": "جزئیات فنی",
            "report": "نشانی گزارش",
        }
        widgets = {
            "description": forms.Textarea(attrs={"rows": 5}),
            "remediation": forms.Textarea(attrs={"rows": 4}),
            "write_up": forms.Textarea(attrs={"rows": 5}),
        }

    def __init__(self, *args, workspace, **kwargs):
        self.workspace = workspace
        super().__init__(*args, **kwargs)
        self.fields["engagement"].queryset = Engagement.objects.filter(workspace=workspace).order_by("-updated_at", "-id")
        self.fields["primary_target"].queryset = Target.objects.filter(workspace=workspace).order_by("address", "pk")
        self.fields["engagement"].required = True
        self.fields["primary_target"].required = True
        self.fields["status"].choices = _localized_choices(Vulnerability.Status, _FINDING_STATUS)
        self.fields["severity"].choices = [("", "مشخص نشده"), *_localized_choices(Vulnerability.Severity, _SEVERITY)]

    def clean(self):
        values = super().clean()
        engagement = values.get("engagement")
        target = values.get("primary_target")
        if engagement is not None and target is not None:
            if engagement.workspace_id != target.workspace_id or engagement.workspace_id != self.workspace.pk:
                self.add_error("primary_target", "ارزیابی و تارگت باید به یک فضای کاری تعلق داشته باشند.")
            elif not EngagementTarget.objects.filter(
                engagement=engagement,
                target=target,
                scope_status=EngagementTarget.ScopeStatus.IN_SCOPE,
            ).exists():
                self.add_error("primary_target", "برای ثبت یافته، این تارگت باید در ارزیابی داخل محدوده باشد.")
        return values


class ParameterForm(forms.Form):
    name = forms.CharField(label="نام پارامتر", max_length=255, strip=True)
    attack_type = forms.CharField(label="نوع‌های حمله", required=False, widget=forms.Textarea(attrs={"rows": 3}))
    site_address = forms.CharField(label="سایت‌های مرتبط", required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, workspace, **kwargs):
        self.workspace = workspace
        self.instance = kwargs.pop("instance", None)
        initial = dict(kwargs.get("initial") or {})
        if self.instance is not None:
            initial.setdefault("name", self.instance.name)
            initial.setdefault("attack_type", "\n".join(item.name for item in self.instance.type.order_by("pk")))
            initial.setdefault("site_address", "\n".join(item.address for item in self.instance.site.filter(workspace=workspace).order_by("pk")))
        kwargs["initial"] = initial
        super().__init__(*args, **kwargs)
        self.fields["attack_type"].help_text = "هر مورد را در یک خط بنویس؛ مثلاً IDOR یا XSS."
        self.fields["site_address"].help_text = "هر سایت را در یک خط بنویس."

    def clean_name(self):
        value = self.cleaned_data["name"].strip()
        existing = Parameter.objects.filter(workspace=self.workspace, name=value)
        if self.instance is not None:
            existing = existing.exclude(pk=self.instance.pk)
        if existing.exists():
            raise forms.ValidationError("این پارامتر در فضای کاری فعلی ثبت شده است.")
        return value

    def clean_attack_type(self):
        return _entries(self.cleaned_data["attack_type"], max_length=100)

    def clean_site_address(self):
        return _entries(self.cleaned_data["site_address"], max_length=512)


class DocumentForm(forms.Form):
    title = forms.CharField(label="عنوان سند", max_length=255, strip=True)
    content = forms.CharField(label="محتوا", required=False, widget=forms.Textarea(attrs={"rows": 14}))
    source_type = forms.ChoiceField(label="نوع سند", choices=Document.SourceType.choices)
    source_label = forms.CharField(label="منبع", max_length=512, required=False)
    engagement = forms.ModelChoiceField(label="ارزیابی", queryset=Engagement.objects.none(), required=False)
    target = forms.ModelChoiceField(label="تارگت", queryset=Target.objects.none(), required=False)
    finding = forms.ModelChoiceField(label="یافته", queryset=Vulnerability.objects.none(), required=False)

    def __init__(self, *args, workspace, **kwargs):
        self.workspace = workspace
        self.instance = kwargs.pop("instance", None)
        initial = dict(kwargs.get("initial") or {})
        if self.instance is not None:
            for key in ("title", "source_type", "source_label", "engagement", "target", "finding"):
                initial.setdefault(key, getattr(self.instance, key))
            revision = self.instance.revisions.filter(number=self.instance.current_revision).only("content").first()
            initial.setdefault("content", revision.content if revision else "")
        else:
            initial.setdefault("source_type", Document.SourceType.NOTE)
        kwargs["initial"] = initial
        super().__init__(*args, **kwargs)
        self.fields["source_type"].choices = [("note", "یادداشت"), ("report", "گزارش")]
        self.fields["engagement"].queryset = Engagement.objects.filter(workspace=workspace).order_by("-updated_at", "-id")
        self.fields["target"].queryset = Target.objects.filter(workspace=workspace).order_by("address", "pk")
        self.fields["finding"].queryset = Vulnerability.objects.filter(
            engagement__workspace=workspace,
            primary_target__workspace=workspace,
        ).order_by("-updated_at", "-id")
        self.fields["content"].help_text = "متن سند نسخه‌بندی می‌شود و در جست‌وجوی دانش قابل استفاده است."

    def clean(self):
        values = super().clean()
        engagement = values.get("engagement")
        target = values.get("target")
        finding = values.get("finding")
        if finding is not None:
            if engagement is None:
                values["engagement"] = engagement = finding.engagement
            if target is None:
                values["target"] = target = finding.primary_target
            if engagement != finding.engagement or target != finding.primary_target:
                self.add_error("finding", "سند باید به همان ارزیابی و تارگتِ یافته متصل شود.")
        if engagement is not None and target is not None:
            if engagement.workspace_id != target.workspace_id or engagement.workspace_id != self.workspace.pk:
                self.add_error("target", "ارزیابی و تارگت باید در یک فضای کاری باشند.")
            elif not EngagementTarget.objects.filter(engagement=engagement, target=target).exists():
                self.add_error("target", "تارگت را ابتدا به ارزیابی وصل کن.")
        return values


class ArtifactForm(forms.Form):
    storage_mode = forms.ChoiceField(label="محل نگهداری", choices=EvidenceArtifact.StorageMode.choices)
    file = forms.FileField(label="فایل", required=False)
    title = forms.CharField(label="عنوان مدرک", max_length=255, required=False)
    local_root = forms.CharField(label="شناسهٔ ریشهٔ محلی", max_length=64, required=False)
    local_path = forms.CharField(label="مسیر نسبی محلی", max_length=1024, required=False)
    machine_label = forms.CharField(label="نام دستگاه", max_length=128, required=False)
    sha256 = forms.CharField(label="SHA-256 فایل محلی", max_length=64, required=False)
    size_bytes = forms.IntegerField(
        label="اندازهٔ فایل محلی (بایت)",
        min_value=0,
        max_value=9_223_372_036_854_775_807,
        required=False,
    )
    kind = forms.ChoiceField(label="نوع فایل", choices=EvidenceArtifact.Kind.choices)
    sensitivity = forms.ChoiceField(label="سطح دسترسی", choices=EvidenceArtifact.Sensitivity.choices)
    engagement = forms.ModelChoiceField(label="ارزیابی", queryset=Engagement.objects.none(), required=False)
    target = forms.ModelChoiceField(label="تارگت", queryset=Target.objects.none(), required=False)
    finding = forms.ModelChoiceField(label="یافته", queryset=Vulnerability.objects.none(), required=False)
    document = forms.ModelChoiceField(label="سند", queryset=Document.objects.none(), required=False)

    def __init__(self, *args, workspace, **kwargs):
        self.workspace = workspace
        initial = dict(kwargs.get("initial") or {})
        initial.setdefault("storage_mode", EvidenceArtifact.StorageMode.UPLOAD)
        initial.setdefault("kind", EvidenceArtifact.Kind.EVIDENCE)
        initial.setdefault("sensitivity", EvidenceArtifact.Sensitivity.RESTRICTED)
        kwargs["initial"] = initial
        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = _localized_choices(EvidenceArtifact.Kind, _ARTIFACT_KIND)
        self.fields["storage_mode"].choices = _localized_choices(EvidenceArtifact.StorageMode, _ARTIFACT_STORAGE)
        self.fields["sensitivity"].choices = _localized_choices(EvidenceArtifact.Sensitivity, _SENSITIVITY)
        self.fields["engagement"].queryset = Engagement.objects.filter(workspace=workspace).order_by("-updated_at", "-id")
        self.fields["target"].queryset = Target.objects.filter(workspace=workspace).order_by("address", "pk")
        self.fields["finding"].queryset = Vulnerability.objects.filter(
            engagement__workspace=workspace,
            primary_target__workspace=workspace,
        ).order_by("-updated_at", "-id")
        self.fields["document"].queryset = Document.objects.filter(workspace=workspace).order_by("-updated_at", "-id")
        self.fields["file"].help_text = "حداکثر ۲۰MiB؛ فایل در فضای خصوصی TAPRepo نگهداری می‌شود."
        self.fields["local_path"].help_text = "مسیر نسبی زیر ریشهٔ محلی تنظیم‌شده؛ مسیر مطلق وارد نکن."
        self.fields["local_root"].help_text = "شناسه‌ای که ایجنت محلی به پوشهٔ مجاز روی دستگاه نگاشت می‌کند."

    def clean_file(self):
        uploaded = self.cleaned_data.get("file")
        if uploaded is None:
            return None
        if uploaded.size == 0:
            raise forms.ValidationError("فایل خالی پذیرفته نمی‌شود.")
        if uploaded.size > MAX_ARTIFACT_BYTES:
            raise forms.ValidationError("اندازهٔ فایل نباید از ۲۰MiB بیشتر باشد.")
        return uploaded

    def clean_local_root(self):
        value = self.cleaned_data.get("local_root", "").strip()
        if value and not LOCAL_ROOT_RE.fullmatch(value):
            raise forms.ValidationError("شناسهٔ ریشه باید فقط از حروف، عدد، نقطه، خط تیره و زیرخط ساخته شود.")
        return value

    def clean_local_path(self):
        value = self.cleaned_data.get("local_path", "").strip()
        if not value:
            return ""
        try:
            return normalize_local_path(value)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean_machine_label(self):
        value = self.cleaned_data.get("machine_label", "").strip()
        if any(ord(char) < 32 for char in value):
            raise forms.ValidationError("نام دستگاه نباید نویسهٔ کنترلی داشته باشد.")
        return value

    def clean_sha256(self):
        value = self.cleaned_data.get("sha256", "").strip().lower()
        if value and not SHA256_RE.fullmatch(value):
            raise forms.ValidationError("SHA-256 باید ۶۴ رقم هگزادسیمال باشد.")
        return value

    def clean(self):
        values = super().clean()
        engagement = values.get("engagement")
        target = values.get("target")
        finding = values.get("finding")
        document = values.get("document")
        storage_mode = values.get("storage_mode")
        if storage_mode == EvidenceArtifact.StorageMode.LOCAL:
            if values.get("file") is not None:
                self.add_error("file", "برای ارجاع محلی، فایل را آپلود نکن.")
            for field in ("local_root", "local_path", "machine_label", "sha256", "size_bytes"):
                if values.get(field) in (None, ""):
                    self.add_error(field, "برای ارجاع محلی این فیلد لازم است.")
        elif storage_mode == EvidenceArtifact.StorageMode.UPLOAD:
            if values.get("file") is None:
                self.add_error("file", "برای بارگذاری خصوصی، یک فایل انتخاب کن.")
            for field in ("local_root", "local_path", "machine_label", "sha256", "size_bytes"):
                if values.get(field) not in (None, ""):
                    self.add_error(field, "این فیلدها فقط برای ارجاع محلی هستند.")
        if finding is not None:
            if engagement is None:
                values["engagement"] = engagement = finding.engagement
            if target is None:
                values["target"] = target = finding.primary_target
            if engagement != finding.engagement or target != finding.primary_target:
                self.add_error("finding", "مدرک باید به همان ارزیابی و تارگتِ یافته متصل شود.")
        if document is not None:
            if engagement is None:
                values["engagement"] = engagement = document.engagement
            if target is None:
                values["target"] = target = document.target
            if engagement != document.engagement or target != document.target:
                self.add_error("document", "مدرک باید به همان ارزیابی و تارگتِ سند متصل شود.")
            if document.finding_id is not None and finding is not None and document.finding_id != finding.pk:
                self.add_error("finding", "یافتهٔ مدرک باید با یافتهٔ سند یکسان باشد.")
        if engagement is not None and target is not None:
            if engagement.workspace_id != target.workspace_id or engagement.workspace_id != self.workspace.pk:
                self.add_error("target", "ارزیابی و تارگت باید در یک فضای کاری باشند.")
            elif not EngagementTarget.objects.filter(engagement=engagement, target=target).exists():
                self.add_error("target", "تارگت را ابتدا به ارزیابی وصل کن.")
        return values


class EventForm(forms.Form):
    engagement = forms.ModelChoiceField(label="ارزیابی", queryset=Engagement.objects.none())
    kind = forms.ChoiceField(label="نوع رویداد", choices=EngagementEvent.Kind.choices)
    summary = forms.CharField(label="شرح رویداد", max_length=1000, widget=forms.Textarea(attrs={"rows": 4}))

    def __init__(self, *args, workspace, **kwargs):
        self.workspace = workspace
        initial = dict(kwargs.get("initial") or {})
        initial.setdefault("kind", EngagementEvent.Kind.NOTE)
        kwargs["initial"] = initial
        super().__init__(*args, **kwargs)
        self.fields["engagement"].queryset = Engagement.objects.filter(workspace=workspace).order_by("-updated_at", "-id")
        self.fields["kind"].choices = _localized_choices(EngagementEvent.Kind, _EVENT_KIND)
