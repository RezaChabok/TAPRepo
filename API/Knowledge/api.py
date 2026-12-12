from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.views import APIView
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from Target.models import EngagementTarget, Target, Vulnerability
from Workspace.models import Engagement
from Workspace.permissions import WorkspaceRolePermission
from Workspace.pagination import WorkspacePagination
from Workspace.services import resolve_membership

from .models import Document, DocumentRevision


class DocumentWriteSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=255, allow_blank=False)
    content = serializers.CharField(allow_blank=True, required=False)
    source_type = serializers.ChoiceField(choices=Document.SourceType.choices, required=False)
    source_label = serializers.CharField(max_length=512, allow_blank=True, required=False)
    engagement = serializers.PrimaryKeyRelatedField(
        queryset=Engagement.objects.none(), allow_null=True, required=False
    )
    target = serializers.PrimaryKeyRelatedField(
        queryset=Target.objects.none(), allow_null=True, required=False
    )
    finding = serializers.PrimaryKeyRelatedField(
        queryset=Vulnerability.objects.none(), allow_null=True, required=False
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

    def validate(self, attrs):
        instance = self.context.get("document")
        engagement = attrs.get("engagement", getattr(instance, "engagement", None))
        target = attrs.get("target", getattr(instance, "target", None))
        finding = attrs.get("finding", getattr(instance, "finding", None))
        if finding is not None:
            if engagement is None:
                attrs["engagement"] = engagement = finding.engagement
            if target is None:
                attrs["target"] = target = finding.primary_target
            if engagement != finding.engagement or target != finding.primary_target:
                raise serializers.ValidationError("Document context must match its linked finding.")
        if engagement is not None and target is not None:
            if engagement.workspace_id != target.workspace_id:
                raise serializers.ValidationError("The engagement and target must belong to the same workspace.")
            if not EngagementTarget.objects.filter(engagement=engagement, target=target).exists():
                raise serializers.ValidationError("Link the target to the engagement before attaching documents.")
        workspace = self.context.get("workspace")
        if workspace is not None and any(
            obj is not None and obj.workspace_id != workspace.pk
            for obj in (engagement, target)
        ):
            raise serializers.ValidationError("Document references must belong to the selected workspace.")
        return attrs


class DocumentListSerializer(serializers.ModelSerializer):
    class Meta:
        model = Document
        fields = [
            "id",
            "title",
            "source_type",
            "source_label",
            "engagement",
            "target",
            "finding",
            "current_revision",
            "created_at",
            "updated_at",
        ]


class DocumentDetailSerializer(DocumentListSerializer):
    content = serializers.SerializerMethodField()

    class Meta(DocumentListSerializer.Meta):
        fields = DocumentListSerializer.Meta.fields + ["content"]

    def get_content(self, obj):
        revision = obj.revisions.filter(number=obj.current_revision).only("content").first()
        return revision.content if revision else ""


class DocumentRevisionSerializer(serializers.ModelSerializer):
    class Meta:
        model = DocumentRevision
        fields = ["id", "number", "content_sha256", "parser_version", "created_at"]


class WorkspaceKnowledgeViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsAuthenticated, WorkspaceRolePermission]
    pagination_class = WorkspacePagination

    def get_workspace_membership(self):
        if not hasattr(self, "_workspace_membership"):
            self._workspace_membership = resolve_membership(self.request)
        return self._workspace_membership

    def get_workspace(self):
        return self.get_workspace_membership().workspace

    def get_queryset(self):
        workspace = self.get_workspace()
        queryset = Document.objects.filter(workspace=workspace).select_related(
            "engagement", "target", "finding"
        )
        engagement_id = self.request.query_params.get("engagement")
        target_id = self.request.query_params.get("target")
        include_all_scopes = self.request.query_params.get("include_all_scopes", "").lower() in {
            "1",
            "true",
            "yes",
        }
        if engagement_id:
            engagement = get_object_or_404(Engagement, pk=engagement_id, workspace=workspace)
            queryset = queryset.filter(Q(engagement__isnull=True) | Q(engagement=engagement))
        elif not include_all_scopes:
            queryset = queryset.filter(engagement__isnull=True)
        if target_id:
            target = get_object_or_404(Target, pk=target_id, workspace=workspace)
            if engagement_id and not EngagementTarget.objects.filter(
                engagement_id=engagement_id, target=target
            ).exists():
                raise ValidationError({"target": "The target is not linked to this engagement."})
            queryset = queryset.filter(Q(target__isnull=True) | Q(target=target))
        elif not engagement_id and not include_all_scopes:
            queryset = queryset.filter(target__isnull=True)
        source_type = self.request.query_params.get("source_type")
        if source_type:
            queryset = queryset.filter(source_type=source_type)
        source_label_prefix = self.request.query_params.get("source_label_prefix", "")
        if source_label_prefix:
            queryset = queryset.filter(source_label__startswith=source_label_prefix[:512])
        return queryset.order_by("-updated_at", "-id")

    def get_serializer_class(self):
        if getattr(self, "action", None) == "list":
            return DocumentListSerializer
        return DocumentDetailSerializer

    def retrieve(self, request, *args, **kwargs):
        document = self.get_object()
        return Response(DocumentDetailSerializer(document).data)

    def create(self, request, *args, **kwargs):
        serializer = DocumentWriteSerializer(data=request.data, context={"workspace": self.get_workspace()})
        serializer.is_valid(raise_exception=True)
        values = dict(serializer.validated_data)
        refs = {field: values.pop(field, None) for field in ("engagement", "target", "finding")}
        with transaction.atomic():
            from .services import create_document

            document = create_document(
                workspace=self.get_workspace(),
                title=values["title"],
                content=values.get("content", ""),
                source_type=values.get("source_type", Document.SourceType.NOTE),
                source_label=values.get("source_label", ""),
            )
            for field, value in refs.items():
                setattr(document, field, value)
            document.save(update_fields=list(refs))
        return Response(
            DocumentDetailSerializer(document).data,
            status=status.HTTP_201_CREATED,
        )

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        document = self.get_object()
        serializer = DocumentWriteSerializer(
            data=request.data,
            partial=partial,
            context={"workspace": self.get_workspace(), "document": document},
        )
        serializer.is_valid(raise_exception=True)
        values = dict(serializer.validated_data)
        refs = {field: values.pop(field) for field in ("engagement", "target", "finding") if field in values}
        with transaction.atomic():
            from .services import update_document

            update_document(document, **values)
            for field, value in refs.items():
                setattr(document, field, value)
            if refs:
                document.save(update_fields=list(refs))
        document.refresh_from_db()
        return Response(DocumentDetailSerializer(document).data)

    def partial_update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        return self.update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        from .services import delete_document

        delete_document(self.get_object())
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=("get",), url_path="revisions")
    def revisions(self, request, pk=None):
        document = self.get_object()
        revisions = document.revisions.order_by("number")
        return Response(DocumentRevisionSerializer(revisions, many=True).data)


class KnowledgeSearchAPIView(APIView):
    permission_classes = [IsAuthenticated, WorkspaceRolePermission]

    def get(self, request):
        workspace = resolve_membership(request).workspace
        query = request.query_params.get("q", "")
        engagement_id = request.query_params.get("engagement")
        target_id = request.query_params.get("target")
        engagement = None
        target = None
        if engagement_id:
            engagement = get_object_or_404(Engagement, pk=engagement_id, workspace=workspace)
        if target_id:
            target = get_object_or_404(Target, pk=target_id, workspace=workspace)
        if engagement and target and not EngagementTarget.objects.filter(
            engagement=engagement, target=target
        ).exists():
            raise ValidationError({"target": "The target is not linked to this engagement."})
        try:
            from .services import SearchUnavailable, search_documents

            limit = int(request.query_params.get("limit", "5"))
            results = search_documents(
                workspace,
                query,
                limit=limit,
                engagement=engagement,
                target=target,
            )
        except SearchUnavailable as exc:
            return Response({"detail": str(exc), "results": []}, status=503)
        except (TypeError, ValueError) as exc:
            raise ValidationError({"query": str(exc)}) from exc
        return Response({"query": query, "results": results})
