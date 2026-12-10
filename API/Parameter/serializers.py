from rest_framework import serializers

from .models import Parameter, Site, Type


class ParameterBatchItemSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=1024, allow_blank=False, trim_whitespace=True)


class ParameterWriteSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=1024, required=False, allow_blank=False, trim_whitespace=True)
    params = ParameterBatchItemSerializer(many=True, required=False, allow_empty=False, max_length=1000)
    site = serializers.CharField(max_length=512, required=False, allow_blank=False, trim_whitespace=True)
    type = serializers.CharField(max_length=128, required=False, allow_blank=False, trim_whitespace=True)

    def validate(self, attrs):
        has_name = "name" in attrs
        has_params = "params" in attrs
        if has_name == has_params:
            raise serializers.ValidationError("Provide exactly one of 'name' or 'params'.")
        if has_name:
            attrs["names"] = [attrs.pop("name")]
        else:
            attrs["names"] = [item["name"] for item in attrs.pop("params")]
        return attrs


class SiteSerializer(serializers.ModelSerializer):
    class Meta:
        model = Site
        fields = ["address"]


class TypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Type
        fields = ["name"]


class ParameterSerializer(serializers.ModelSerializer):
    site = serializers.SerializerMethodField()
    type = TypeSerializer(many=True, read_only=True)
    count = serializers.SerializerMethodField()

    def get_site(self, obj):
        prefetched = getattr(obj, "_prefetched_objects_cache", {}).get("site")
        if prefetched is None:
            sites = obj.site.filter(workspace_id=obj.workspace_id)
        else:
            sites = [site for site in prefetched if site.workspace_id == obj.workspace_id]
        return SiteSerializer(sites, many=True).data

    def get_count(self, obj):
        # Viewsets/local list commands annotate this count to avoid per-row queries.
        if hasattr(obj, "site_count"):
            return obj.site_count
        return obj.site.filter(workspace_id=obj.workspace_id).count()

    class Meta:
        model = Parameter
        fields = ["name", "type", "site", "count"]


class ParameterV1Serializer(ParameterSerializer):
    class Meta(ParameterSerializer.Meta):
        fields = ["id", *ParameterSerializer.Meta.fields]
