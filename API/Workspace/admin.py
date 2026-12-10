from django.contrib import admin

from .models import Engagement, EngagementEvent, Workspace, WorkspaceMembership


class WorkspaceMembershipInline(admin.TabularInline):
    model = WorkspaceMembership
    extra = 0


@admin.register(Workspace)
class WorkspaceAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "personal_owner", "is_quarantined", "created_at")
    list_filter = ("is_quarantined",)
    search_fields = ("name",)
    inlines = (WorkspaceMembershipInline,)


@admin.register(WorkspaceMembership)
class WorkspaceMembershipAdmin(admin.ModelAdmin):
    list_display = ("workspace", "user", "role", "created_at")
    list_filter = ("role",)
    search_fields = ("workspace__name", "user__username")


@admin.register(Engagement)
class EngagementAdmin(admin.ModelAdmin):
    list_display = ("title", "workspace", "status", "current_phase", "updated_at")
    list_filter = ("status", "workspace")
    search_fields = ("title", "methodology_key", "authorization_reference")
    readonly_fields = ("created_at", "updated_at")


@admin.register(EngagementEvent)
class EngagementEventAdmin(admin.ModelAdmin):
    list_display = ("engagement", "kind", "summary", "created_by", "created_at")
    list_filter = ("kind", "created_at")
    search_fields = ("engagement__title", "summary")
    readonly_fields = ("engagement", "kind", "summary", "details", "created_by", "created_at")
