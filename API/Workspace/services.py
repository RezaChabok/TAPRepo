from django.db import transaction
from rest_framework.exceptions import PermissionDenied, ValidationError

from .models import Workspace, WorkspaceMembership


@transaction.atomic
def resolve_membership(request):
    user = request.user
    if not user or not user.is_authenticated:
        raise PermissionDenied("Authentication is required.")

    memberships = WorkspaceMembership.objects.filter(
        user=user,
        workspace__is_quarantined=False,
    ).select_related("workspace")
    query_params = getattr(request, "query_params", getattr(request, "GET", {}))
    requested_id = request.headers.get("X-TAPRepo-Workspace") or query_params.get("workspace")
    if requested_id:
        try:
            requested_id = int(requested_id)
        except (TypeError, ValueError) as exc:
            raise ValidationError({"workspace": "Must be a valid workspace ID."}) from exc
        membership = memberships.filter(workspace_id=requested_id).first()
        if membership is None:
            raise PermissionDenied("You are not a member of the requested workspace.")
        return membership

    membership_list = list(memberships[:2])
    if not membership_list:
        workspace, _ = Workspace.objects.get_or_create(
            personal_owner=user,
            defaults={"name": f"{user.get_username()}'s workspace"[:128]},
        )
        if workspace.is_quarantined:
            raise PermissionDenied("Quarantined workspaces are not accessible.")
        membership, _ = WorkspaceMembership.objects.get_or_create(
            workspace=workspace,
            user=user,
            defaults={"role": WorkspaceMembership.Role.ADMIN},
        )
        return membership
    if len(membership_list) > 1:
        raise ValidationError({"workspace": "Select a workspace with X-TAPRepo-Workspace."})
    return membership_list[0]


def require_editor(membership):
    if membership.role not in {WorkspaceMembership.Role.EDITOR, WorkspaceMembership.Role.ADMIN}:
        raise PermissionDenied("Editor access is required for this operation.")
