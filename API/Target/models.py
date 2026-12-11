import ipaddress
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.utils.deconstruct import deconstructible


def validate_ip_address(value):
    try:
        ipaddress.ip_address(value)
    except ValueError as exc:
        raise ValidationError("Enter a valid IPv4 or IPv6 address.") from exc


def validate_cidr(value):
    try:
        if "/" not in value:
            raise ValueError("CIDR prefix is required")
        ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise ValidationError("Enter a valid IPv4 or IPv6 network in CIDR notation.") from exc


def validate_asn(value):
    candidate = value.upper().removeprefix("AS")
    if not candidate.isascii() or not candidate.isdigit() or not 1 <= int(candidate) <= 4294967295:
        raise ValidationError("Enter an ASN such as AS15169 or 15169.")


class Subdomain(models.Model):
    address = models.TextField()

    def __str__(self):
        return self.address


class IP(models.Model):
    # Keep the legacy SQLite TEXT column; validate new writes at the interface.
    ip = models.TextField(validators=[validate_ip_address])

    def __str__(self):
        return self.ip


class CIDR(models.Model):
    # Keep the legacy SQLite TEXT column and accept both address families.
    ip = models.TextField(validators=[validate_cidr])

    def __str__(self):
        return self.ip


class ASN(models.Model):
    ip = models.TextField(validators=[validate_asn])

    def __str__(self):
        return self.ip


class FindingType(models.Model):
    """Reusable classification; occurrence-specific evidence stays on Vulnerability."""

    name = models.TextField(unique=True)

    def __str__(self):
        return self.name


@deconstructible
class PrivateArtifactStorage(FileSystemStorage):
    """Private local storage; artifact links are served only by authorized API views."""

    def __init__(self):
        from django.conf import settings

        super().__init__(
            location=settings.TAPREPO_ARTIFACT_ROOT,
            base_url="/private-artifacts/",
            file_permissions_mode=0o600,
            directory_permissions_mode=0o700,
        )

    def url(self, name):
        raise ValueError("Private artifacts do not have public URLs.")


def artifact_upload_path(instance, filename):
    del instance, filename
    return uuid.uuid4().hex


class Vulnerability(models.Model):
    # Legacy API/model name retained. Each new attached row is an occurrence.
    name = models.TextField(null=True, blank=True)
    attack_vector = models.TextField(null=True, blank=True)
    finding_type = models.ForeignKey(
        FindingType, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="occurrences",
    )
    description = models.TextField(null=True, blank=True)
    cvss = models.TextField(null=True, blank=True)
    write_up = models.TextField(null=True, blank=True)
    report = models.TextField(null=True, blank=True)

    class Status(models.TextChoices):
        NEW = "new", "New"
        TRIAGED = "triaged", "Triaged"
        CONFIRMED = "confirmed", "Confirmed"
        DUPLICATE = "duplicate", "Duplicate"
        ACCEPTED_RISK = "accepted_risk", "Accepted risk"
        FIXED = "fixed", "Fixed"
        CLOSED = "closed", "Closed"

    class Severity(models.TextChoices):
        INFO = "info", "Informational"
        LOW = "low", "Low"
        MEDIUM = "medium", "Medium"
        HIGH = "high", "High"
        CRITICAL = "critical", "Critical"

    # Explicit context for new engagement-scoped findings. The legacy M2M
    # relationship remains available to preserve existing API records.
    engagement = models.ForeignKey(
        "Workspace.Engagement",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="findings",
    )
    primary_target = models.ForeignKey(
        "Target.Target",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="primary_findings",
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NEW)
    severity = models.CharField(max_length=16, choices=Severity.choices, blank=True)
    confidence = models.DecimalField(max_digits=4, decimal_places=3, null=True, blank=True)
    remediation = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=("engagement", "status", "id"), name="finding_engage_status_idx"),
            models.Index(fields=("primary_target", "status", "id"), name="finding_target_status_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(confidence__isnull=True)
                | models.Q(confidence__gte=0, confidence__lte=1),
                name="finding_confidence_range",
            ),
        ]

    def __str__(self):
        return self.name or "Unspecified finding"


class AbstractBaseModel(models.Model):
    workspace = models.ForeignKey(
        "Workspace.Workspace",
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_records",
    )
    address = models.TextField(null=True, blank=True)
    name = models.TextField(null=True, blank=True)
    subdomains = models.ManyToManyField(Subdomain, blank=True)
    ips = models.ManyToManyField(IP, blank=True)
    cidrs = models.ManyToManyField(CIDR, blank=True)
    asns = models.ManyToManyField(ASN, blank=True)
    behind_cdn = models.BooleanField(null=True, blank=True)
    vulnerabilities = models.ManyToManyField(Vulnerability, blank=True)

    class Meta:
        abstract = True
        constraints = [
            models.UniqueConstraint(
                fields=("workspace", "address"),
                name="%(app_label)s_%(class)s_workspace_address_unique",
            ),
        ]

    def update_related_items(self, field_name, data_list, model_class, field_key="address", operation="add"):
        if operation not in {"add", "remove", "replace"}:
            raise ValueError("operation must be add, remove, or replace")
        if data_list is None:
            return

        manager = getattr(self, field_name)
        if operation == "replace":
            manager.clear()
        for value in data_list:
            lookup = {field_key: value}
            if operation == "remove":
                matches = manager.filter(**lookup)
                if matches.exists():
                    manager.remove(*matches)
                continue
            existing = model_class.objects.filter(**lookup).first()
            if existing is None:
                existing = model_class.objects.create(**lookup)
            manager.add(existing)

    def add_related_items(self, field_name, data_list, model_class, field_key="address"):
        """Compatibility wrapper with non-destructive add semantics."""
        self.update_related_items(field_name, data_list, model_class, field_key, "add")

    def update_vulnerabilities(self, items, operation="add"):
        if operation not in {"add", "remove", "replace"}:
            raise ValueError("operation must be add, remove, or replace")
        if items is None:
            return
        manager = self.vulnerabilities
        if operation == "replace":
            manager.clear()
        for item in items:
            name = item["name"]
            attack_vector = item["attack_vector"]
            if operation == "remove":
                matches = manager.filter(name=name, attack_vector=attack_vector)
                manager.remove(*matches)
                continue

            finding_type, _ = FindingType.objects.get_or_create(name=attack_vector)
            occurrence = Vulnerability.objects.create(
                name=name,
                attack_vector=attack_vector,
                finding_type=finding_type,
                description=item.get("description"),
                cvss=str(item["cvss"]) if item.get("cvss") is not None else None,
                write_up=item.get("write_up"),
                report=item.get("report"),
            )
            manager.add(occurrence)

    def add_vulnerabilities(self, vulnerabilities_data):
        """Compatibility wrapper; new writes always create independent occurrences."""
        self.update_vulnerabilities(vulnerabilities_data, "add")


class Site(AbstractBaseModel):
    pass


class Target(AbstractBaseModel):
    SubSite = models.ManyToManyField(Site, blank=True)


class EngagementTarget(models.Model):
    class ScopeStatus(models.TextChoices):
        PENDING_REVIEW = "pending_review", "Pending review"
        IN_SCOPE = "in_scope", "In scope"
        OUT_OF_SCOPE = "out_of_scope", "Out of scope"
        EXCLUDED = "excluded", "Excluded"

    engagement = models.ForeignKey(
        "Workspace.Engagement", on_delete=models.CASCADE, related_name="target_links"
    )
    target = models.ForeignKey(Target, on_delete=models.CASCADE, related_name="engagement_links")
    scope_status = models.CharField(
        max_length=20, choices=ScopeStatus.choices, default=ScopeStatus.PENDING_REVIEW
    )
    scope_notes = models.TextField(blank=True)
    authorization_reference = models.CharField(max_length=512, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("id",)
        constraints = [
            models.UniqueConstraint(
                fields=("engagement", "target"), name="engagement_target_unique"
            ),
        ]
        indexes = [
            models.Index(fields=("engagement", "scope_status"), name="engage_target_scope_idx"),
            models.Index(fields=("target", "engagement"), name="target_engage_lookup_idx"),
        ]


class EvidenceArtifact(models.Model):
    class StorageMode(models.TextChoices):
        UPLOAD = "upload", "Private upload"
        LOCAL = "local", "Local reference"

    class Kind(models.TextChoices):
        RECON = "recon", "Recon"
        EVIDENCE = "evidence", "Evidence"
        POC = "poc", "Proof of concept"
        REPORT = "report", "Report"
        REQUEST_RESPONSE = "request_response", "Request/response"
        SCRIPT = "script", "Script"
        SCOPE = "scope", "Scope"
        STATE = "state", "Engagement state"
        OTHER = "other", "Other"

    class Sensitivity(models.TextChoices):
        RESTRICTED = "restricted", "Restricted"
        CONFIDENTIAL = "confidential", "Confidential"
        INTERNAL = "internal", "Internal"

    workspace = models.ForeignKey(
        "Workspace.Workspace", on_delete=models.PROTECT, related_name="artifacts"
    )
    engagement = models.ForeignKey(
        "Workspace.Engagement",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="artifacts",
    )
    target = models.ForeignKey(
        Target, null=True, blank=True, on_delete=models.PROTECT, related_name="artifacts"
    )
    finding = models.ForeignKey(
        Vulnerability,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="artifacts",
    )
    document = models.ForeignKey(
        "Knowledge.Document",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="artifacts",
    )
    file = models.FileField(
        storage=PrivateArtifactStorage(), upload_to=artifact_upload_path, blank=True
    )
    storage_mode = models.CharField(
        max_length=16,
        choices=StorageMode.choices,
        default=StorageMode.UPLOAD,
    )
    local_root = models.CharField(max_length=64, blank=True)
    local_path = models.CharField(max_length=1024, blank=True)
    machine_label = models.CharField(max_length=128, blank=True)
    title = models.CharField(max_length=255)
    kind = models.CharField(max_length=32, choices=Kind.choices, default=Kind.OTHER)
    original_filename = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveBigIntegerField()
    content_type = models.CharField(max_length=127, blank=True)
    sensitivity = models.CharField(
        max_length=16, choices=Sensitivity.choices, default=Sensitivity.RESTRICTED
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="taprepo_artifacts_uploaded",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")
        indexes = [
            models.Index(fields=("workspace", "engagement", "created_at"), name="artifact_scope_time_idx"),
            models.Index(fields=("target", "created_at"), name="artifact_target_time_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=("workspace", "local_root", "local_path"),
                condition=models.Q(storage_mode="local"),
                name="artifact_local_reference_unique",
            ),
        ]
