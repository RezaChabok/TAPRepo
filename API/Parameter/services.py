from django.db import transaction

from .models import Parameter, Site, Type


@transaction.atomic
def store_parameters(names, *, workspace, site_address=None, type_name=None):
    """Store a validated batch and its scoped records in one transaction."""
    site = None
    if site_address is not None:
        site, _ = Site.objects.get_or_create(address=site_address, workspace=workspace)
    parameter_type = None
    if type_name is not None:
        parameter_type, _ = Type.objects.get_or_create(name=type_name)

    records = []
    for name in names:
        parameter, _ = Parameter.objects.get_or_create(name=name, workspace=workspace)
        if site is not None:
            parameter.site.add(site)
        if parameter_type is not None:
            parameter.type.add(parameter_type)
        records.append(parameter)
    return records
