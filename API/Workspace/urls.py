from rest_framework.routers import DefaultRouter

from .views import EngagementEventViewSet, EngagementViewSet, WorkspaceViewSet

router = DefaultRouter()
router.register("workspaces", WorkspaceViewSet, basename="workspace")
router.register("engagements", EngagementViewSet, basename="engagement")
router.register("engagement-events", EngagementEventViewSet, basename="engagement-event")

urlpatterns = router.urls
