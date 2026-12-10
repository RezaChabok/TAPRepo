from rest_framework.permissions import BasePermission, SAFE_METHODS

from .services import require_editor, resolve_membership


class WorkspaceRolePermission(BasePermission):
    """Allow reads to members and writes only to editors or admins."""

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return True
        membership = resolve_membership(request)
        view._workspace_membership = membership
        require_editor(membership)
        return True
