import ipaddress

from rest_framework import serializers

from .models import ASN, CIDR, IP, Site, Subdomain, Target, Vulnerability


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
