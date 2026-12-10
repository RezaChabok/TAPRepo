from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .api import KnowledgeSearchAPIView, WorkspaceKnowledgeViewSet

router = DefaultRouter()
router.register("documents", WorkspaceKnowledgeViewSet, basename="knowledge-document")

urlpatterns = [
    path("search/", KnowledgeSearchAPIView.as_view(), name="knowledge-search"),
    path("", include(router.urls)),
]
