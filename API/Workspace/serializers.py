from rest_framework import serializers

from .models import Engagement, EngagementEvent, Workspace


class WorkspaceReadSerializer(serializers.ModelSerializer):
    role = serializers.SerializerMethodField()

    class Meta:
        model = Workspace
        fields = ["id", "name", "role", "created_at"]

    def get_role(self, obj):
        membership = self.context.get("memberships", {}).get(obj.pk)
        return membership.role if membership else None


class WorkspaceCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=128, allow_blank=False)


class EngagementSerializer(serializers.ModelSerializer):
    workspace = serializers.PrimaryKeyRelatedField(read_only=True)
    created_by = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = Engagement
        fields = [
            "id",
            "workspace",
            "title",
            "status",
            "methodology_key",
            "methodology_version",
            "current_phase",
            "authorization_reference",
            "rules_of_engagement",
            "state",
            "start_date",
            "end_date",
            "created_by",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ("id", "created_at", "updated_at")

    def validate(self, attrs):
        start = attrs.get("start_date", getattr(self.instance, "start_date", None))
        end = attrs.get("end_date", getattr(self.instance, "end_date", None))
        if start is not None and end is not None and end < start:
            raise serializers.ValidationError({"end_date": "Must be on or after start_date."})
        if "state" in attrs and not isinstance(attrs["state"], dict):
            raise serializers.ValidationError({"state": "Must be a JSON object."})
        next_status = attrs.get("status", getattr(self.instance, "status", Engagement.Status.PLANNED))
        if next_status == Engagement.Status.ACTIVE:
            if not attrs.get("authorization_reference", getattr(self.instance, "authorization_reference", "")).strip():
                raise serializers.ValidationError(
                    {"authorization_reference": "Record the authorization reference before starting an engagement."}
                )
            if not attrs.get("rules_of_engagement", getattr(self.instance, "rules_of_engagement", "")).strip():
                raise serializers.ValidationError(
                    {"rules_of_engagement": "Record the approved rules of engagement before starting."}
                )
            for field in ("methodology_key", "methodology_version", "current_phase"):
                value = attrs.get(field, getattr(self.instance, field, ""))
                if not value.strip():
                    raise serializers.ValidationError(
                        {field: "Set the methodology, version, and active phase before starting."}
                    )
            if self.instance is None:
                raise serializers.ValidationError(
                    {"status": "Create the engagement, link its targets, and mark authorized targets in scope before starting."}
                )
            from Target.models import EngagementTarget

            if not EngagementTarget.objects.filter(
                engagement=self.instance,
                scope_status=EngagementTarget.ScopeStatus.IN_SCOPE,
            ).exists():
                raise serializers.ValidationError(
                    {"status": "Mark at least one authorized target in scope before starting."}
                )
        return attrs


class EngagementEventSerializer(serializers.ModelSerializer):
    engagement = serializers.PrimaryKeyRelatedField(queryset=Engagement.objects.none())
    created_by = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = EngagementEvent
        fields = ["id", "engagement", "kind", "summary", "details", "created_by", "created_at"]
        read_only_fields = ("id", "created_at")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        workspace = self.context.get("workspace")
        if workspace is not None:
            self.fields["engagement"].queryset = Engagement.objects.filter(workspace=workspace)

    def validate_details(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Must be a JSON object.")
        return value
