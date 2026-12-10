from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .api_serializers import (
    VihPostPageSerializer,
    VihRAGResponseSerializer,
    VihSummarySerializer,
    VihTweetPageSerializer,
)
from .repository import (
    VihInvalidQuery,
    VihStoreError,
    get_summary,
    list_feed,
    search_rag,
)


def _unavailable_response():
    return Response(
        {"code": "vih_store_unavailable", "detail": "The configured VIH data store is not available."},
        status=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def _integer_parameter(request, name, default, minimum, maximum):
    raw = request.query_params.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise VihInvalidQuery(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise VihInvalidQuery(f"{name} must be between {minimum} and {maximum}")
    return value


class VihSummaryAPI(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = VihSummarySerializer

    def get(self, request):
        return Response(self.serializer_class(get_summary()).data)


class _VihFeedAPI(APIView):
    permission_classes = [IsAuthenticated]
    kind = ""

    def get(self, request):
        try:
            limit = _integer_parameter(request, "limit", 20, 1, 100)
            offset = _integer_parameter(request, "offset", 0, 0, 10_000_000)
            query = request.query_params.get("q", "")
            page = list_feed(self.kind, query=query, limit=limit, offset=offset)
        except VihInvalidQuery as exc:
            return Response({"code": "invalid_query", "detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except VihStoreError:
            return _unavailable_response()
        return Response(self.serializer_class(page).data)


class VihTweetsAPI(_VihFeedAPI):
    kind = "tweets"
    serializer_class = VihTweetPageSerializer


class VihPostsAPI(_VihFeedAPI):
    kind = "posts"
    serializer_class = VihPostPageSerializer


class VihRAGSearchAPI(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = VihRAGResponseSerializer

    def get(self, request):
        query = request.query_params.get("q", "")
        try:
            limit = _integer_parameter(request, "limit", 5, 1, 20)
            results = search_rag(query, limit=limit)
        except VihInvalidQuery as exc:
            return Response({"code": "invalid_query", "detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except VihStoreError:
            return _unavailable_response()
        return Response(self.serializer_class({"query": query, "count": len(results), "results": results}).data)
