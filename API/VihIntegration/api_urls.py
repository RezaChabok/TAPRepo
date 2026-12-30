from django.urls import path

from . import api
from . import agent_api
from . import ingest_api

urlpatterns = [
    path("ingest/", ingest_api.VihIngestAPI.as_view(), name="vih-ingest"),
    path("summary/", api.VihSummaryAPI.as_view(), name="vih-summary"),
    path("tweets/", api.VihTweetsAPI.as_view(), name="vih-tweets"),
    path("posts/", api.VihPostsAPI.as_view(), name="vih-posts"),
    path("rag/search/", api.VihRAGSearchAPI.as_view(), name="vih-rag-search"),
    path("rag/changes/", api.VihChangesAPI.as_view(), name="vih-changes"),
    path("rag/archive-receipt/", api.VihArchiveReceiptAPI.as_view(), name="vih-archive-receipt"),
    path("rag/export/", api.VihRAGExportAPI.as_view(), name="vih-rag-export"),
    path("agent-context/", agent_api.VihAgentContextAPI.as_view(), name="vih-agent-context"),
    path(
        "methodology-proposals/",
        agent_api.MethodologyProposalCollectionAPI.as_view(),
        name="vih-methodology-proposals",
    ),
    path(
        "methodology-proposals/<int:pk>/review/",
        agent_api.MethodologyProposalReviewAPI.as_view(),
        name="vih-methodology-proposal-review",
    ),
    path(
        "methodology-proposals/<int:pk>/export/",
        agent_api.MethodologyProposalExportAPI.as_view(),
        name="vih-methodology-proposal-export",
    ),
]
