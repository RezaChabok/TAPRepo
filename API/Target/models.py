import ipaddress

from django.core.exceptions import ValidationError
from django.db import models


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
