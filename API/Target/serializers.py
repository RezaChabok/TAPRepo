import ipaddress
import hashlib
import re
from pathlib import PurePosixPath

from rest_framework import serializers

from Knowledge.models import Document
from Workspace.models import Engagement

from .models import (
    ASN,
    CIDR,
    IP,
    EngagementTarget,
    EvidenceArtifact,
    FindingType,
    Site,
    Subdomain,
    Target,
    Vulnerability,
)
from .artifact_metadata import (
    LOCAL_ROOT_RE,
    MAX_ARTIFACT_BYTES,
    SHA256_RE,
    normalize_local_path,
)


class SubdomainSerializer(serializers.ModelSerializer):
    class Meta:
        model = Subdomain
        exclude = ("id",)


class IPSerializer(serializers.ModelSerializer):
    ip = serializers.IPAddressField(protocol="both")

    class Meta:
        model = IP
        fields = ["ip"]


class CIDRSerializer(serializers.ModelSerializer):
    ip = serializers.CharField(max_length=64)

    class Meta:
        model = CIDR
        fields = ["ip"]

    def validate_ip(self, value):
        try:
            if "/" not in value:
                raise ValueError("CIDR prefix is required")
            ipaddress.ip_network(value, strict=False)
        except ValueError as exc:
            raise serializers.ValidationError("Enter an IPv4 or IPv6 CIDR network.") from exc
        return value


class ASNSerializer(serializers.ModelSerializer):
    ip = serializers.CharField(max_length=32)

    class Meta:
        model = ASN
        fields = ["ip"]

    def validate_ip(self, value):
        candidate = value.upper().removeprefix("AS")
        if not candidate.isascii() or not candidate.isdigit() or not 1 <= int(candidate) <= 4294967295:
            raise serializers.ValidationError("Enter an ASN such as AS15169 or 15169.")
        return value


class VulnerabilitySerializer(serializers.ModelSerializer):
    class Meta:
        model = Vulnerability
        fields = ["name", "attack_vector", "description", "cvss", "write_up", "report"]


class VulnerabilityInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=255, allow_blank=False)
    attack_vector = serializers.CharField(max_length=100, allow_blank=False)
    description = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    cvss = serializers.DecimalField(
        max_digits=3, decimal_places=1, min_value=0, max_value=10,
        required=False, allow_null=True,
    )
    write_up = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    report = serializers.URLField(required=False, allow_blank=True, allow_null=True)


class SiteSerializer(serializers.ModelSerializer):
    subdomains = SubdomainSerializer(many=True, read_only=True)
    ips = IPSerializer(many=True, read_only=True)
    cidrs = CIDRSerializer(many=True, read_only=True)
    asns = ASNSerializer(many=True, read_only=True)
    vulnerabilities = VulnerabilitySerializer(many=True, read_only=True)

    class Meta:
        model = Site
        fields = ["address", "name", "subdomains", "ips", "cidrs", "asns", "behind_cdn", "vulnerabilities"]


class TargetSerializer(serializers.ModelSerializer):
    subdomains = SubdomainSerializer(many=True, read_only=True)
    ips = IPSerializer(many=True, read_only=True)
    cidrs = CIDRSerializer(many=True, read_only=True)
    asns = ASNSerializer(many=True, read_only=True)
    vulnerabilities = VulnerabilitySerializer(many=True, read_only=True)
    SubSite = serializers.SerializerMethodField()

    def get_SubSite(self, obj):
        prefetched = getattr(obj, "_prefetched_objects_cache", {}).get("SubSite")
        if prefetched is None:
            sites = obj.SubSite.filter(workspace_id=obj.workspace_id)
        else:
            sites = [site for site in prefetched if site.workspace_id == obj.workspace_id]
        return SiteSerializer(sites, many=True).data

    class Meta:
        model = Target
        fields = ["address", "name", "SubSite", "subdomains", "ips", "cidrs", "asns", "behind_cdn", "vulnerabilities"]


class TargetV1Serializer(TargetSerializer):
    class Meta(TargetSerializer.Meta):
        fields = ["id", *TargetSerializer.Meta.fields]


class TargetWriteSerializer(serializers.Serializer):
    address = serializers.CharField(max_length=512, allow_blank=False)
    name = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    behind_cdn = serializers.BooleanField(required=False, allow_null=True)
    subdomains = serializers.ListField(child=serializers.CharField(max_length=253, allow_blank=False), required=False)
    ips = serializers.ListField(child=serializers.IPAddressField(protocol="both"), required=False)
    cidrs = serializers.ListField(child=serializers.CharField(max_length=64), required=False)
    asns = serializers.ListField(child=serializers.CharField(max_length=32), required=False)
    vulnerabilities = VulnerabilityInputSerializer(many=True, required=False)
    relationship_mode = serializers.ChoiceField(choices=("add", "remove", "replace"), default="add")

    def validate_cidrs(self, values):
        for value in values:
            try:
                if "/" not in value:
                    raise ValueError("CIDR prefix is required")
                ipaddress.ip_network(value, strict=False)
            except ValueError as exc:
                raise serializers.ValidationError(f"Invalid CIDR value: {value!r}.") from exc
        return values

    def validate_asns(self, values):
        for value in values:
            candidate = value.upper().removeprefix("AS")
            if not candidate.isascii() or not candidate.isdigit() or not 1 <= int(candidate) <= 4294967295:
                raise serializers.ValidationError(f"Invalid ASN value: {value!r}.")
        return values


class EngagementTargetSerializer(serializers.ModelSerializer):
    engagement = serializers.PrimaryKeyRelatedField(queryset=Engagement.objects.none())
    target = serializers.PrimaryKeyRelatedField(queryset=Target.objects.none())

    class Meta:
        model = EngagementTarget
        fields = [
            "id",
            "engagement",
            "target",
            "scope_status",
            "scope_notes",
            "authorization_reference",
            "created_at",
        ]
        read_only_fields = ("id", "created_at")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        workspace = self.context.get("workspace")
        if workspace is not None:
            self.fields["engagement"].queryset = Engagement.objects.filter(workspace=workspace)
            self.fields["target"].queryset = Target.objects.filter(workspace=workspace)

    def validate(self, attrs):
        engagement = attrs.get("engagement", getattr(self.instance, "engagement", None))
        target = attrs.get("target", getattr(self.instance, "target", None))
        if engagement is None or target is None or engagement.workspace_id != target.workspace_id:
            raise serializers.ValidationError("The engagement and target must belong to the same workspace.")
        return attrs


class FindingSerializer(serializers.ModelSerializer):
    engagement = serializers.PrimaryKeyRelatedField(queryset=Engagement.objects.none())
    primary_target = serializers.PrimaryKeyRelatedField(queryset=Target.objects.none())
    name = serializers.CharField(max_length=255, allow_blank=False)
    attack_vector = serializers.CharField(max_length=100, allow_blank=False)
    finding_type = serializers.CharField(source="finding_type.name", read_only=True)
    confidence = serializers.DecimalField(
        max_digits=4, decimal_places=3, min_value=0, max_value=1, allow_null=True, required=False
    )

    class Meta:
        model = Vulnerability
        fields = [
            "id",
            "engagement",
            "primary_target",
            "name",
            "attack_vector",
            "finding_type",
            "description",
            "status",
            "severity",
            "confidence",
            "cvss",
            "remediation",
            "write_up",
            "report",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ("id", "finding_type", "created_at", "updated_at")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        workspace = self.context.get("workspace")
        if workspace is not None:
            self.fields["engagement"].queryset = Engagement.objects.filter(workspace=workspace)
            self.fields["primary_target"].queryset = Target.objects.filter(workspace=workspace)

    def validate(self, attrs):
        engagement = attrs.get("engagement", getattr(self.instance, "engagement", None))
        target = attrs.get("primary_target", getattr(self.instance, "primary_target", None))
        if engagement is None or target is None or engagement.workspace_id != target.workspace_id:
            raise serializers.ValidationError("A finding must link an engagement and target in the same workspace.")
        link = EngagementTarget.objects.filter(engagement=engagement, target=target).first()
        if link is None or link.scope_status != EngagementTarget.ScopeStatus.IN_SCOPE:
            raise serializers.ValidationError(
                {"primary_target": "Mark this target in scope for the engagement before adding findings."}
            )
        return attrs

    def create(self, validated_data):
        target = validated_data["primary_target"]
        attack_vector = validated_data.get("attack_vector") or "Unspecified"
        finding_type, _ = FindingType.objects.get_or_create(name=attack_vector)
        finding = Vulnerability.objects.create(finding_type=finding_type, **validated_data)
        target.vulnerabilities.add(finding)
        return finding

    def update(self, instance, validated_data):
        previous_target = instance.primary_target
        attack_vector = validated_data.get("attack_vector", instance.attack_vector) or "Unspecified"
        instance.finding_type, _ = FindingType.objects.get_or_create(name=attack_vector)
        finding = super().update(instance, validated_data)
        if previous_target and previous_target.pk != finding.primary_target_id:
            previous_target.vulnerabilities.remove(finding)
        finding.primary_target.vulnerabilities.add(finding)
        return finding


class EvidenceArtifactSerializer(serializers.ModelSerializer):
    engagement = serializers.PrimaryKeyRelatedField(
        queryset=Engagement.objects.none(), allow_null=True, required=False
    )
    target = serializers.PrimaryKeyRelatedField(
        queryset=Target.objects.none(), allow_null=True, required=False
    )
    finding = serializers.PrimaryKeyRelatedField(
        queryset=Vulnerability.objects.none(), allow_null=True, required=False
    )
    document = serializers.PrimaryKeyRelatedField(
        queryset=Document.objects.none(), allow_null=True, required=False
    )
    title = serializers.CharField(max_length=255, required=False, allow_blank=True)
    storage_mode = serializers.ChoiceField(
        choices=EvidenceArtifact.StorageMode.choices,
        required=False,
        default=EvidenceArtifact.StorageMode.UPLOAD,
    )
    file = serializers.FileField(write_only=True, required=False, allow_empty_file=False)
    original_filename = serializers.CharField(max_length=255, required=False, allow_blank=True)
    sha256 = serializers.CharField(max_length=64, required=False, allow_blank=True)
    size_bytes = serializers.IntegerField(min_value=0, max_value=9_223_372_036_854_775_807, required=False)
    content_type = serializers.CharField(max_length=127, required=False, allow_blank=True)
    local_root = serializers.CharField(max_length=64, required=False, allow_blank=True)
    local_path = serializers.CharField(max_length=1024, required=False, allow_blank=True)
    machine_label = serializers.CharField(max_length=128, required=False, allow_blank=True)
    download = serializers.SerializerMethodField()

    class Meta:
        model = EvidenceArtifact
        fields = [
            "id",
            "engagement",
            "target",
            "finding",
            "document",
            "title",
            "kind",
            "storage_mode",
            "file",
            "original_filename",
            "sha256",
            "size_bytes",
            "content_type",
            "local_root",
            "local_path",
            "machine_label",
            "sensitivity",
            "download",
            "created_at",
        ]
        read_only_fields = (
            "id",
            "download",
            "created_at",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        workspace = self.context.get("workspace")
        if workspace is not None:
            self.fields["engagement"].queryset = Engagement.objects.filter(workspace=workspace)
            self.fields["target"].queryset = Target.objects.filter(workspace=workspace)
            self.fields["finding"].queryset = Vulnerability.objects.filter(
                primary_target__workspace=workspace
            )
            self.fields["document"].queryset = Document.objects.filter(workspace=workspace)

    def get_download(self, obj):
        if obj.storage_mode == EvidenceArtifact.StorageMode.LOCAL:
            return None
        return f"/api/v1/artifacts/{obj.pk}/download/"

    def validate_storage_mode(self, value):
        return value

    def validate_local_root(self, value):
        value = value.strip()
        if value and not LOCAL_ROOT_RE.fullmatch(value):
            raise serializers.ValidationError("Use a short identifier for the configured local root.")
        return value

    def validate_local_path(self, value):
        if not value:
            return ""
        try:
            return normalize_local_path(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc

    def validate_machine_label(self, value):
        value = value.strip()
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise serializers.ValidationError("Machine label cannot contain control characters.")
        return value

    def validate_original_filename(self, value):
        value = value.replace("\\", "/").split("/")[-1]
        value = re.sub(r"[\x00-\x1f\x7f]", "", value).strip()
        if len(value) > 255:
            value = value[:255]
        return value

    def validate_sha256(self, value):
        value = value.lower().strip()
        if value and not SHA256_RE.fullmatch(value):
            raise serializers.ValidationError("Enter a 64-character SHA-256 digest.")
        return value

    def validate_file(self, value):
        if value.size > MAX_ARTIFACT_BYTES:
            raise serializers.ValidationError("Artifact size exceeds the 20 MiB limit.")
        return value

    def validate(self, attrs):
        instance = self.instance
        storage_mode = attrs.get(
            "storage_mode",
            getattr(instance, "storage_mode", EvidenceArtifact.StorageMode.UPLOAD),
        )
        uploaded = attrs.get("file")
        if instance is not None and storage_mode != instance.storage_mode:
            raise serializers.ValidationError({"storage_mode": "Artifact storage mode cannot be changed after creation."})
        if instance is not None and uploaded is not None:
            raise serializers.ValidationError({"file": "Existing artifact contents are immutable; create a new artifact instead."})
        local_root = attrs.get("local_root", getattr(instance, "local_root", "")).strip()
        local_path = attrs.get("local_path", getattr(instance, "local_path", "")).strip()
        machine_label = attrs.get("machine_label", getattr(instance, "machine_label", "")).strip()

        if storage_mode == EvidenceArtifact.StorageMode.LOCAL:
            if uploaded is not None:
                raise serializers.ValidationError({"file": "Local references do not upload file contents."})
            sha256 = attrs.get("sha256", getattr(instance, "sha256", ""))
            size_bytes = attrs.get("size_bytes", getattr(instance, "size_bytes", None))
            missing = [
                field
                for field, value in (
                    ("local_root", local_root),
                    ("local_path", local_path),
                    ("machine_label", machine_label),
                    ("sha256", sha256),
                    ("size_bytes", size_bytes),
                )
                if value in ("", None)
            ]
            if missing:
                raise serializers.ValidationError({field: "This field is required for a local reference." for field in missing})
            if not sha256 or not SHA256_RE.fullmatch(sha256):
                raise serializers.ValidationError({"sha256": "Enter a 64-character SHA-256 digest."})
            original_filename = attrs.get(
                "original_filename", getattr(instance, "original_filename", "")
            ).strip()
            if not original_filename:
                original_filename = PurePosixPath(local_path).name
                if instance is None or "original_filename" in attrs:
                    attrs["original_filename"] = original_filename
            if (
                not attrs.get("title", getattr(instance, "title", "")).strip()
                and (instance is None or "title" in attrs)
            ):
                attrs["title"] = original_filename
            attrs["local_root"] = local_root
            attrs["local_path"] = local_path
            attrs["machine_label"] = machine_label
        else:
            if uploaded is None and instance is None:
                raise serializers.ValidationError({"file": "A file is required for a private upload."})
            if any(
                attrs.get(field) not in ("", None)
                for field in ("local_root", "local_path", "machine_label", "sha256", "size_bytes")
            ):
                raise serializers.ValidationError({"local_path": "Local path metadata is only valid for local references."})

        finding = attrs.get("finding", getattr(instance, "finding", None))
        document = attrs.get("document", getattr(instance, "document", None))
        engagement = attrs.get(
            "engagement",
            getattr(instance, "engagement", getattr(finding, "engagement", None)),
        )
        target = attrs.get(
            "target",
            getattr(instance, "target", getattr(finding, "primary_target", None)),
        )
        if finding is not None:
            if engagement is None:
                attrs["engagement"] = engagement = finding.engagement
            if target is None:
                attrs["target"] = target = finding.primary_target
            if engagement != finding.engagement or target != finding.primary_target:
                raise serializers.ValidationError("Artifact context must match its linked finding.")
        if document is not None:
            if engagement is None:
                attrs["engagement"] = engagement = document.engagement
            if target is None:
                attrs["target"] = target = document.target
            if engagement != document.engagement or target != document.target:
                raise serializers.ValidationError("Artifact context must match its linked document.")
            if (
                document.finding_id is not None
                and finding is not None
                and document.finding_id != finding.pk
            ):
                raise serializers.ValidationError("Artifact finding must match its linked document.")
        if engagement is not None and target is not None:
            if engagement.workspace_id != target.workspace_id:
                raise serializers.ValidationError("The engagement and target must belong to the same workspace.")
            if not EngagementTarget.objects.filter(engagement=engagement, target=target).exists():
                raise serializers.ValidationError("Link the target to the engagement before attaching artifacts.")
        workspace = self.context.get("workspace")
        if workspace is not None and any(
            item is not None and item.workspace_id != workspace.pk
            for item in (
                engagement,
                target,
                finding.primary_target if finding else None,
                document,
            )
        ):
            raise serializers.ValidationError("Artifact references must belong to the selected workspace.")
        return attrs

    def create(self, validated_data):
        if validated_data.get("storage_mode") == EvidenceArtifact.StorageMode.LOCAL:
            validated_data.pop("file", None)
            workspace = validated_data.pop("workspace")
            local_root = validated_data["local_root"]
            local_path = validated_data["local_path"]
            artifact, _created = self.Meta.model.objects.update_or_create(
                workspace=workspace,
                storage_mode=EvidenceArtifact.StorageMode.LOCAL,
                local_root=local_root,
                local_path=local_path,
                defaults=validated_data,
            )
            return artifact

        uploaded = validated_data["file"]
        digest = hashlib.sha256()
        for chunk in uploaded.chunks():
            digest.update(chunk)
        if hasattr(uploaded, "seek"):
            uploaded.seek(0)
        name = (uploaded.name or "artifact").replace("\\", "/").split("/")[-1]
        name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()[:255] or "artifact"
        if not validated_data.get("title", "").strip():
            validated_data["title"] = name
        validated_data.update(
            storage_mode=EvidenceArtifact.StorageMode.UPLOAD,
            original_filename=name,
            sha256=digest.hexdigest(),
            size_bytes=uploaded.size,
            content_type=(uploaded.content_type or "")[:127],
            local_root="",
            local_path="",
            machine_label="",
        )
        instance = None
        try:
            instance = self.Meta.model(**validated_data)
            instance.save()
            return instance
        except Exception:
            if instance is not None and re.fullmatch(r"[0-9a-f]{32}", instance.file.name or ""):
                instance.file.storage.delete(instance.file.name)
            raise
