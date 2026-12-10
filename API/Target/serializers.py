import ipaddress
import hashlib
import re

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


MAX_ARTIFACT_BYTES = 50 * 1024 * 1024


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
    file = serializers.FileField(write_only=True, allow_empty_file=False)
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
            "file",
            "original_filename",
            "sha256",
            "size_bytes",
            "content_type",
            "sensitivity",
            "download",
            "created_at",
        ]
        read_only_fields = (
            "id",
            "original_filename",
            "sha256",
            "size_bytes",
            "content_type",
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
        return f"/api/v1/artifacts/{obj.pk}/download/"

    def validate_file(self, value):
        if value.size > MAX_ARTIFACT_BYTES:
            raise serializers.ValidationError("Artifact size exceeds the 50 MiB limit.")
        return value

    def validate(self, attrs):
        finding = attrs.get("finding")
        document = attrs.get("document")
        engagement = attrs.get("engagement", getattr(finding, "engagement", None))
        target = attrs.get("target", getattr(finding, "primary_target", None))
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
            original_filename=name,
            sha256=digest.hexdigest(),
            size_bytes=uploaded.size,
            content_type=(uploaded.content_type or "")[:127],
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
