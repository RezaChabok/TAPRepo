from django.contrib import admin

from .models import Document, DocumentRevision, MethodologyProposal


class DocumentRevisionInline(admin.TabularInline):
    model = DocumentRevision
    extra = 0
    readonly_fields = ("number", "content_sha256", "parser_version", "created_at")


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("title", "workspace", "engagement", "target", "source_type", "updated_at")
    list_filter = ("source_type", "workspace")
    search_fields = ("title", "source_label")
    inlines = (DocumentRevisionInline,)


@admin.register(DocumentRevision)
class DocumentRevisionAdmin(admin.ModelAdmin):
    list_display = ("document", "number", "content_sha256", "created_at")
    readonly_fields = ("document", "number", "content", "content_sha256", "parser_version", "created_at")


@admin.register(MethodologyProposal)
class MethodologyProposalAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "methodology_key", "workspace", "status", "created_at")
    list_filter = ("status", "change_type", "workspace")
    search_fields = ("title", "methodology_key", "change_summary")
    readonly_fields = ("citations", "created_by", "reviewed_by", "reviewed_at", "created_at", "updated_at")
