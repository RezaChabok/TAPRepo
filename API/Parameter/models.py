from django.db import models

class Type(models.Model):
    name = models.TextField(unique=True)

    def __str__(self):
        return f"{self.name}"


class Site(models.Model):
    workspace = models.ForeignKey(
        "Workspace.Workspace",
        on_delete=models.PROTECT,
        related_name="parameter_sites",
    )
    address = models.TextField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("workspace", "address"),
                name="parameter_site_workspace_address_unique",
            ),
        ]

    def __str__(self):
        return f"{self.address}"


# Backwards-compatible import name; the migration model/table is Parameter.Site.
ParameterSite = Site


class Parameter(models.Model):
    workspace = models.ForeignKey(
        "Workspace.Workspace",
        on_delete=models.PROTECT,
        related_name="parameters",
    )
    count = models.IntegerField(default=1, editable=False)

    class Meta:
        ordering = []
        constraints = [
            models.UniqueConstraint(fields=("workspace", "name"), name="parameter_workspace_name_unique"),
        ]

    name = models.TextField()
    type = models.ManyToManyField(Type, blank=True)
    site = models.ManyToManyField(ParameterSite, blank=True)

    def __str__(self):
        return self.name

    @staticmethod
    def get_rank(top: int):
        
        if isinstance(top, int):return Parameter.objects.all()[:top]
        return "Enter integer number!!!"
    
    @staticmethod
    def get_by_type(type_name: str):
        type_obj = Type.objects.filter(name=type_name).first()
        return Parameter.objects.filter(type=type_obj)