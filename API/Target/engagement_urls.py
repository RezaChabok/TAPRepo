from rest_framework.routers import DefaultRouter

from .engagement_views import EvidenceArtifactViewSet, EngagementTargetViewSet, FindingViewSet

router = DefaultRouter()
router.register("engagement-targets", EngagementTargetViewSet, basename="engagement-target")
router.register("findings", FindingViewSet, basename="finding")
router.register("artifacts", EvidenceArtifactViewSet, basename="artifact")

urlpatterns = router.urls
