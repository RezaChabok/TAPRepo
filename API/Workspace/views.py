from django.db import transaction
from rest_framework import mixins, viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status

from .models import Engagement, EngagementEvent, Workspace, WorkspaceMembership
from .permissions import WorkspaceRolePermission
from .pagination import WorkspacePagination
from .serializers import (
    EngagementEventSerializer,
    EngagementSerializer,
    WorkspaceCreateSerializer,
    WorkspaceReadSerializer,
)
from .services import resolve_membership


class WorkspaceViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsAuthenticated]
    serializer_class = WorkspaceReadSerializer
    pagination_class = WorkspacePagination

    def get_queryset(self):
        return Workspace.objects.filter(
            memberships__user=self.request.user,
            is_quarantined=False,
        ).distinct().order_by("name", "id")

    def get_serializer_class(self):
        if self.action == "create":
            return WorkspaceCreateSerializer
        return WorkspaceReadSerializer

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.request is None:
            context["memberships"] = {}
            return context
        context["memberships"] = {
            item.workspace_id: item
            for item in WorkspaceMembership.objects.filter(
                user=self.request.user,
                workspace__in=self.get_queryset(),
            )
        }
        return context

    def create(self, request, *args, **kwargs):
        serializer = WorkspaceCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            workspace = Workspace.objects.create(name=serializer.validated_data["name"].strip())
            membership = WorkspaceMembership.objects.create(
                workspace=workspace,
                user=request.user,
                role=WorkspaceMembership.Role.ADMIN,
            )
        return Response(
            WorkspaceReadSerializer(
                workspace,
                context={"memberships": {workspace.pk: membership}},
            ).data,
            status=status.HTTP_201_CREATED,
        )


class WorkspaceScopedViewSet:
    permission_classes = [IsAuthenticated, WorkspaceRolePermission]

    def get_workspace_membership(self):
        if not hasattr(self, "_workspace_membership"):
            self._workspace_membership = resolve_membership(self.request)
        return self._workspace_membership

    def get_workspace(self):
        return self.get_workspace_membership().workspace


class EngagementViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    WorkspaceScopedViewSet,
    viewsets.GenericViewSet,
):
    serializer_class = EngagementSerializer
    pagination_class = WorkspacePagination

    def get_queryset(self):
        return Engagement.objects.filter(workspace=self.get_workspace()).select_related(
            "created_by"
        )

    def perform_create(self, serializer):
        engagement = serializer.save(workspace=self.get_workspace(), created_by=self.request.user)
        EngagementEvent.objects.create(
            engagement=engagement,
            kind=EngagementEvent.Kind.NOTE,
            summary="Engagement created.",
            created_by=self.request.user,
        )

    def perform_update(self, serializer):
        previous = serializer.instance
        old_status = previous.status
        old_phase = previous.current_phase
        old_state = previous.state
        engagement = serializer.save()
        events = []
        if old_status != engagement.status:
            events.append(
                EngagementEvent(
                    engagement=engagement,
                    kind=EngagementEvent.Kind.STATUS,
                    summary=f"Status changed from {old_status} to {engagement.status}.",
                    created_by=self.request.user,
                )
            )
        if old_phase != engagement.current_phase:
            events.append(
                EngagementEvent(
                    engagement=engagement,
                    kind=EngagementEvent.Kind.PHASE,
                    summary=f"Phase changed to {engagement.current_phase or 'unspecified'}.",
                    created_by=self.request.user,
                )
            )
        if old_state != engagement.state:
            events.append(
                EngagementEvent(
                    engagement=engagement,
                    kind=EngagementEvent.Kind.AGENT_ACTION,
                    summary="Operational engagement state updated.",
                    created_by=self.request.user,
                )
            )
        if events:
            EngagementEvent.objects.bulk_create(events)


class EngagementEventViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    WorkspaceScopedViewSet,
    viewsets.GenericViewSet,
):
    serializer_class = EngagementEventSerializer
    pagination_class = WorkspacePagination

    def get_queryset(self):
        queryset = EngagementEvent.objects.filter(
            engagement__workspace=self.get_workspace()
        ).select_related("engagement", "created_by")
        engagement_id = self.request.query_params.get("engagement")
        if engagement_id:
            queryset = queryset.filter(engagement_id=engagement_id)
        return queryset

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.request is None:
            return context
        context["workspace"] = self.get_workspace()
        return context

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)
