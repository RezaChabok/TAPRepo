from django.http import FileResponse
from django.db import transaction
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status

from Workspace.permissions import WorkspaceRolePermission
from Workspace.models import EngagementEvent
from Workspace.pagination import WorkspacePagination
from Workspace.services import resolve_membership

from .models import EngagementTarget, EvidenceArtifact, Vulnerability
from .serializers import (
    EngagementTargetSerializer,
    EvidenceArtifactSerializer,
    FindingSerializer,
)


class WorkspaceScopedMixin:
    permission_classes = [IsAuthenticated, WorkspaceRolePermission]

    def get_workspace_membership(self):
        if not hasattr(self, "_workspace_membership"):
            self._workspace_membership = resolve_membership(self.request)
        return self._workspace_membership

    def get_workspace(self):
        return self.get_workspace_membership().workspace

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.request is None:
            return context
        context["workspace"] = self.get_workspace()
        return context


class EngagementTargetViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    WorkspaceScopedMixin,
    viewsets.GenericViewSet,
):
    serializer_class = EngagementTargetSerializer
    pagination_class = WorkspacePagination

    def get_queryset(self):
        queryset = EngagementTarget.objects.filter(
            engagement__workspace=self.get_workspace()
        ).select_related("engagement", "target")
        engagement_id = self.request.query_params.get("engagement")
        target_id = self.request.query_params.get("target")
        if engagement_id:
            queryset = queryset.filter(engagement_id=engagement_id)
        if target_id:
            queryset = queryset.filter(target_id=target_id)
        return queryset

    @transaction.atomic
    def perform_create(self, serializer):
        link = serializer.save()
        EngagementEvent.objects.create(
            engagement=link.engagement,
            kind=EngagementEvent.Kind.SCOPE,
            summary=f"Target {link.target.address or link.target_id} linked with scope status {link.scope_status}.",
            created_by=self.request.user,
        )

    @transaction.atomic
    def perform_update(self, serializer):
        old_status = serializer.instance.scope_status
        link = serializer.save()
        if old_status != link.scope_status:
            EngagementEvent.objects.create(
                engagement=link.engagement,
                kind=EngagementEvent.Kind.SCOPE,
                summary=f"Target {link.target.address or link.target_id} scope changed to {link.scope_status}.",
                created_by=self.request.user,
            )


class FindingViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    WorkspaceScopedMixin,
    viewsets.GenericViewSet,
):
    serializer_class = FindingSerializer
    pagination_class = WorkspacePagination

    def get_queryset(self):
        queryset = Vulnerability.objects.filter(
            engagement__workspace=self.get_workspace(),
            primary_target__workspace=self.get_workspace(),
        ).select_related("engagement", "primary_target", "finding_type")
        for field in ("engagement", "primary_target", "status", "severity"):
            value = self.request.query_params.get(field)
            if value:
                queryset = queryset.filter(**{f"{field}_id" if field in {"engagement", "primary_target"} else field: value})
        return queryset

    @transaction.atomic
    def perform_create(self, serializer):
        finding = serializer.save()
        EngagementEvent.objects.create(
            engagement=finding.engagement,
            kind=EngagementEvent.Kind.AGENT_ACTION,
            summary=f"Finding created: {finding.name or 'untitled'}.",
            details={"finding_id": finding.pk, "target_id": finding.primary_target_id},
            created_by=self.request.user,
        )

    @transaction.atomic
    def perform_update(self, serializer):
        old_status = serializer.instance.status
        finding = serializer.save()
        if old_status != finding.status:
            EngagementEvent.objects.create(
                engagement=finding.engagement,
                kind=EngagementEvent.Kind.AGENT_ACTION,
                summary=f"Finding {finding.pk} status changed to {finding.status}.",
                details={"finding_id": finding.pk, "status": finding.status},
                created_by=self.request.user,
            )


class EvidenceArtifactViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    WorkspaceScopedMixin,
    viewsets.GenericViewSet,
):
    serializer_class = EvidenceArtifactSerializer
    pagination_class = WorkspacePagination
    parser_classes = (MultiPartParser, FormParser, JSONParser)

    def get_queryset(self):
        queryset = EvidenceArtifact.objects.filter(workspace=self.get_workspace()).select_related(
            "engagement", "target", "finding", "document"
        )
        for field in ("engagement", "target", "finding", "document", "storage_mode"):
            value = self.request.query_params.get(field)
            if value:
                filter_name = f"{field}_id" if field in {"engagement", "target", "finding", "document"} else field
                queryset = queryset.filter(**{filter_name: value})
        return queryset

    @action(detail=False, methods=("post",), url_path="bulk-associate")
    @transaction.atomic
    def bulk_associate(self, request):
        items = request.data.get("items") if isinstance(request.data, dict) else None
        if not isinstance(items, list) or not items:
            raise ValidationError({"items": "Provide a non-empty array of artifact associations."})
        if len(items) > 20:
            raise ValidationError({"items": "Submit at most 20 artifact associations per request."})

        updated = []
        errors = []
        for index, item in enumerate(items):
            artifact_id = item.get("id") if isinstance(item, dict) else None
            try:
                if not isinstance(item, dict):
                    raise ValidationError("Item must be an object.")
                if artifact_id is None:
                    raise ValidationError("Item is missing id.")
                fields = {key: item[key] for key in ("engagement", "target") if key in item}
                if not fields:
                    raise ValidationError("Item must include engagement or target.")

                artifact = self.get_queryset().filter(pk=artifact_id).first()
                if artifact is None:
                    raise NotFound("Artifact was not found in the selected workspace.")
                serializer = self.get_serializer(artifact, data=fields, partial=True)
                serializer.is_valid(raise_exception=True)
                saved = serializer.save()
                updated.append(
                    {
                        "id": saved.pk,
                        "engagement": saved.engagement_id,
                        "target": saved.target_id,
                    }
                )
            except (NotFound, ValidationError) as exc:
                errors.append({"index": index, "id": artifact_id, "detail": exc.detail})
        return Response({"updated": len(updated), "items": updated, "errors": errors})

    def perform_create(self, serializer):
        artifact = None
        is_new_reference = True
        values = serializer.validated_data
        if values.get("storage_mode") == EvidenceArtifact.StorageMode.LOCAL:
            is_new_reference = not EvidenceArtifact.objects.filter(
                workspace=self.get_workspace(),
                storage_mode=EvidenceArtifact.StorageMode.LOCAL,
                local_root=values.get("local_root", ""),
                local_path=values.get("local_path", ""),
            ).exists()
        try:
            with transaction.atomic():
                artifact = serializer.save(workspace=self.get_workspace(), created_by=self.request.user)
                if artifact.engagement_id and is_new_reference:
                    EngagementEvent.objects.create(
                        engagement=artifact.engagement,
                        kind=EngagementEvent.Kind.AGENT_ACTION,
                        summary=f"Artifact attached: {artifact.title}.",
                        details={"artifact_id": artifact.pk, "kind": artifact.kind},
                        created_by=self.request.user,
                    )
        except Exception:
            if artifact is not None and artifact.file.name:
                artifact.file.storage.delete(artifact.file.name)
            raise

    @action(detail=True, methods=("get",), url_path="download")
    def download(self, request, pk=None):
        artifact = self.get_object()
        if artifact.storage_mode == EvidenceArtifact.StorageMode.LOCAL:
            return Response(
                {
                    "detail": "This file is stored only on its registered local device.",
                    "storage_mode": EvidenceArtifact.StorageMode.LOCAL,
                    "local_root": artifact.local_root,
                    "local_path": artifact.local_path,
                    "machine_label": artifact.machine_label,
                },
                status=status.HTTP_409_CONFLICT,
            )
        try:
            file_handle = artifact.file.open("rb")
        except (FileNotFoundError, OSError, ValueError) as exc:
            raise ValidationError({"file": "The private artifact is unavailable on this installation."}) from exc
        return FileResponse(
            file_handle,
            as_attachment=True,
            filename=artifact.original_filename,
            content_type=artifact.content_type or "application/octet-stream",
        )
