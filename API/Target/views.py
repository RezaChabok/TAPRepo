from django.db.models import Prefetch, Q
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .models import Site, Subdomain, Target
from .serializers import SubdomainSerializer, TargetSerializer, TargetV1Serializer, TargetWriteSerializer
from .services import save_target
from Workspace.permissions import WorkspaceRolePermission
from Workspace.pagination import WorkspacePagination
from Workspace.services import resolve_membership


class TargetViewSet(viewsets.ModelViewSet):
    serializer_class = TargetSerializer
    permission_classes = [IsAuthenticated, WorkspaceRolePermission]
    pagination_class = WorkspacePagination

    def is_api_request(self):
        request = getattr(self, "request", None)
        return request is None or request.path.startswith("/api/v1/")

    def paginate_queryset(self, queryset):
        if self.is_api_request():
            return super().paginate_queryset(queryset)
        return None

    def get_serializer_class(self):
        if self.is_api_request():
            if self.action in {"create", "update", "partial_update", "update_target"}:
                return TargetWriteSerializer
            return TargetV1Serializer
        return TargetSerializer

    def serialize_target(self, target):
        serializer_class = (
            TargetV1Serializer
            if self.is_api_request()
            else TargetSerializer
        )
        return serializer_class(target).data

    def get_workspace_membership(self):
        if not hasattr(self, "_workspace_membership"):
            self._workspace_membership = resolve_membership(self.request)
        return self._workspace_membership

    def get_queryset(self):
        membership = self.get_workspace_membership()
        scoped_sites = Site.objects.filter(workspace=membership.workspace).prefetch_related(
            "subdomains", "ips", "cidrs", "asns", "vulnerabilities",
        )
        queryset = Target.objects.prefetch_related(
            "subdomains", "ips", "cidrs", "asns", "vulnerabilities",
            Prefetch("SubSite", queryset=scoped_sites),
        ).filter(workspace=membership.workspace).order_by("id")
        address = self.request.query_params.get("address")
        if address:
            queryset = queryset.filter(address=address)
        return queryset

    @action(detail=False, methods=["get"])
    def all_subdomains(self, request):
        workspace = self.get_workspace_membership().workspace
        subdomains = Subdomain.objects.filter(
            Q(target__workspace=workspace) | Q(site__workspace=workspace),
        ).distinct().order_by("address")
        return Response(SubdomainSerializer(subdomains, many=True).data)

    def create(self, request, *args, **kwargs):
        membership = self.get_workspace_membership()
        write_serializer = TargetWriteSerializer(data=request.data)
        write_serializer.is_valid(raise_exception=True)
        target, _ = save_target(write_serializer.validated_data, workspace=membership.workspace)
        return Response(self.serialize_target(target), status=status.HTTP_200_OK)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        membership = self.get_workspace_membership()
        target = self.get_object()
        serializer = TargetWriteSerializer(data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        values.setdefault("address", target.address)

        if values["address"] != target.address and Target.objects.filter(
            workspace=membership.workspace,
            address=values["address"],
        ).exclude(pk=target.pk).exists():
            raise ValidationError({"address": "A target with this address already exists in the workspace."})

        target, _ = save_target(values, workspace=membership.workspace, instance=target)
        if target is None:
            raise NotFound("Target no longer exists in the selected workspace.")
        return Response(self.serialize_target(target))

    def partial_update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        return self.update(request, *args, **kwargs)

    @action(detail=False, methods=["put"])
    def update_target(self, request, pk=None):
        membership = self.get_workspace_membership()
        write_serializer = TargetWriteSerializer(data=request.data)
        write_serializer.is_valid(raise_exception=True)
        target, _ = save_target(
            write_serializer.validated_data,
            workspace=membership.workspace,
            existing_only=True,
        )
        if target is None:
            return Response(
                {"error": "No target found with the given address"},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(self.serialize_target(target))
