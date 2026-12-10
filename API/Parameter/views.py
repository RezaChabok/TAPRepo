from django.db.models import Count, Prefetch, Q
from rest_framework import status, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .models import Parameter, Site
from .serializers import ParameterSerializer, ParameterV1Serializer, ParameterWriteSerializer
from .services import store_parameters
from Workspace.permissions import WorkspaceRolePermission
from Workspace.pagination import WorkspacePagination
from Workspace.services import resolve_membership


class ParameterViewSet(viewsets.ModelViewSet):
    queryset = Parameter.objects.order_by("name")
    serializer_class = ParameterSerializer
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
            if self.action in {"create", "update", "partial_update"}:
                return ParameterWriteSerializer if self.action == "create" else ParameterV1Serializer
            return ParameterV1Serializer
        if self.action in {"create", "update", "partial_update"}:
            return ParameterWriteSerializer
        return ParameterSerializer

    def get_workspace_membership(self):
        if not hasattr(self, "_workspace_membership"):
            self._workspace_membership = resolve_membership(self.request)
        return self._workspace_membership

    def get_queryset(self):
        membership = self.get_workspace_membership()
        scoped_sites = Site.objects.filter(workspace=membership.workspace)
        return super().get_queryset().filter(workspace=membership.workspace).annotate(
            site_count=Count(
                "site",
                filter=Q(site__workspace=membership.workspace),
                distinct=True,
            ),
        ).prefetch_related(
            Prefetch("site", queryset=scoped_sites),
        )

    def list(self, request, *args, **kwargs):
        membership = self.get_workspace_membership()
        queryset = self.get_queryset()
        site = request.query_params.get("site")
        type_name = request.query_params.get("type")
        top = request.query_params.get("top")

        if site:
            queryset = queryset.filter(site__address=site, site__workspace=membership.workspace)
        if type_name:
            queryset = queryset.filter(type__name=type_name)
        queryset = queryset.distinct()
        if top is not None:
            try:
                top = int(top)
            except (TypeError, ValueError) as exc:
                raise ValidationError({"top": "Must be an integer."}) from exc
            if top < 0 or top > 10000:
                raise ValidationError({"top": "Must be between 0 and 10000."})
            queryset = queryset.order_by("-site_count", "name")[:top]

        if self.is_api_request():
            if top is None:
                page = self.paginate_queryset(queryset)
                if page is not None:
                    records = self.get_serializer(page, many=True).data
                    return self.get_paginated_response(records)
            return Response(self.get_serializer(queryset, many=True).data)
        names = queryset.values_list("name", flat=True)
        return Response(names)

    def create(self, request, *args, **kwargs):
        membership = self.get_workspace_membership()
        serializer = ParameterWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        records = store_parameters(
            values["names"],
            workspace=membership.workspace,
            site_address=values.get("site"),
            type_name=values.get("type"),
        )
        if request.path.startswith("/api/v1/"):
            data = ParameterV1Serializer(
                records if "params" in request.data else records[0],
                many="params" in request.data,
                context=self.get_serializer_context(),
            ).data
            return Response(data, status=status.HTTP_201_CREATED)
        if "params" in request.data:
            return Response({"done": "done"}, status=status.HTTP_200_OK)
        return Response(ParameterSerializer(records[0], context=self.get_serializer_context()).data, status=status.HTTP_200_OK)
