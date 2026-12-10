from django.db import transaction

from .models import ASN, CIDR, IP, Subdomain, Target


RELATED_FIELDS = (
    ("subdomains", Subdomain, "address"),
    ("ips", IP, "ip"),
    ("cidrs", CIDR, "ip"),
    ("asns", ASN, "ip"),
)


@transaction.atomic
def save_target(validated_data, *, workspace, existing_only=False, instance=None):
    """Persist one scoped target and its associations atomically after validation."""
    address = validated_data.get("address")
    if instance is not None:
        target = Target.objects.select_for_update().filter(
            pk=instance.pk,
            workspace=workspace,
        ).first()
        if target is None:
            return None, False
        created = False
    elif existing_only:
        target = Target.objects.select_for_update().filter(address=address, workspace=workspace).first()
        if target is None:
            return None, False
        created = False
    else:
        target, created = Target.objects.get_or_create(address=address, workspace=workspace)

    if "address" in validated_data:
        target.address = address
    if "name" in validated_data:
        target.name = validated_data["name"]
    if "behind_cdn" in validated_data:
        target.behind_cdn = validated_data["behind_cdn"]

    operation = validated_data.get("relationship_mode", "add")
    for field_name, model_class, field_key in RELATED_FIELDS:
        if field_name in validated_data:
            target.update_related_items(
                field_name,
                validated_data[field_name],
                model_class,
                field_key=field_key,
                operation=operation,
            )

    if "vulnerabilities" in validated_data:
        target.update_vulnerabilities(validated_data["vulnerabilities"], operation=operation)

    target.save()
    return target, created


@transaction.atomic
def save_site(validated_data, *, workspace):
    """Persist one scoped target-site association atomically."""
    from .models import Site

    site, created = Site.objects.get_or_create(
        address=validated_data["address"],
        workspace=workspace,
    )
    if "name" in validated_data:
        site.name = validated_data["name"]
    if "behind_cdn" in validated_data:
        site.behind_cdn = validated_data["behind_cdn"]

    operation = validated_data.get("relationship_mode", "add")
    for field_name, model_class, field_key in RELATED_FIELDS:
        if field_name in validated_data:
            site.update_related_items(
                field_name,
                validated_data[field_name],
                model_class,
                field_key=field_key,
                operation=operation,
            )
    if "vulnerabilities" in validated_data:
        site.update_vulnerabilities(validated_data["vulnerabilities"], operation=operation)
    site.save()
    return site, created
