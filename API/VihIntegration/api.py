import hashlib
import json

from django.db import DatabaseError
from django.db.models import Prefetch
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware, now
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .api_serializers import (
    VihPostPageSerializer,
    VihRAGExportPageSerializer,
    VihRAGResponseSerializer,
    VihSummarySerializer,
    VihTweetPageSerializer,
)
from .models import VihArchiveReceipt, VihArticle, VihArticleChunk, VihArticleEvent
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


def export_record(article):
    return {
        "article_id": article.article_id,
        "record_sha256": article.record_sha256,
        "chunker_version": article.chunker_version,
        "title": article.title,
        "source": article.source,
        "url": article.url,
        "published_at": article.published_at,
        "updated_at": article.updated_at,
        "chunks": [
            {
                "chunk_id": chunk.chunk_id,
                "chunker_version": chunk.chunker_version,
                "ordinal": chunk.ordinal,
                "char_start": chunk.char_start,
                "char_end": chunk.char_end,
                "text": chunk.chunk_text,
            }
            for chunk in article.chunks.all()
        ],
    }


class VihRAGExportAPI(APIView):
    """Export bounded, citation-ready VIH chunks for a local semantic index."""

    permission_classes = [IsAuthenticated]
    serializer_class = VihRAGExportPageSerializer

    def get(self, request):
        try:
            exported_at = now()
            limit = _integer_parameter(request, "limit", 2, 1, 2)
            after = request.query_params.get("after", "").strip()
            if len(after) > 128:
                raise VihInvalidQuery("after must be a valid article cursor")
            updated_since = request.query_params.get("updated_since", "").strip()
            if len(updated_since) > 64:
                raise VihInvalidQuery("updated_since must be an ISO-8601 timestamp")
            modified_after = None
            if updated_since:
                modified_after = parse_datetime(updated_since)
                if modified_after is None or not is_aware(modified_after):
                    raise VihInvalidQuery("updated_since must be an ISO-8601 timestamp with a timezone")

            articles = VihArticle.objects.order_by("article_id")
            if after:
                articles = articles.filter(article_id__gt=after)
            if modified_after is not None:
                articles = articles.filter(updated_at__gte=modified_after)
            page = list(
                articles.prefetch_related(
                    Prefetch(
                        "chunks",
                        queryset=VihArticleChunk.objects.order_by("ordinal"),
                    )
                )[: limit + 1]
            )
            has_more = len(page) > limit
            page = page[:limit]
            results = [export_record(article) for article in page]
        except VihInvalidQuery as exc:
            return Response(
                {"code": "invalid_query", "detail": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except DatabaseError:
            return _unavailable_response()

        next_cursor = page[-1].article_id if has_more and page else None
        return Response(
            self.serializer_class(
                {
                    "result_count": len(results),
                    "limit": limit,
                    "exported_at": exported_at,
                    "next_cursor": next_cursor,
                    "results": results,
                }
            ).data
        )


class VihChangesAPI(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            after = _integer_parameter(request, "after", 0, 0, 2**63 - 1)
            limit = _integer_parameter(request, "limit", 50, 1, 100)
            rows = list(VihArticleEvent.objects.filter(pk__gt=after).order_by("pk").values(
                "id", "article_id", "sequence", "operation",
            )[:limit + 1])
            result = rows[:limit]
            return Response({"results": result, "next_cursor": result[-1]["id"] if result else after,
                             "has_more": len(rows) > limit})
        except VihInvalidQuery as exc:
            raise serializers.ValidationError({"cursor": str(exc)}) from exc
        except DatabaseError:
            return _unavailable_response()


class VihReceiptSerializer(serializers.Serializer):
    article_id = serializers.CharField(max_length=128)
    record_sha256 = serializers.RegexField(r"^[a-f0-9]{64}\Z")
    chunker_version = serializers.CharField(max_length=64)
    payload_sha256 = serializers.RegexField(r"^[a-f0-9]{64}\Z")


class VihArchiveReceiptAPI(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = VihReceiptSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        try:
            article = VihArticle.objects.prefetch_related("chunks").filter(
                pk=data["article_id"], record_sha256=data["record_sha256"],
                chunker_version=data["chunker_version"],
            ).first()
            if not article:
                return Response({"code": "revision_changed"}, status=status.HTTP_409_CONFLICT)
            record = export_record(article)
            record.pop("updated_at")
            encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if hashlib.sha256(encoded.encode("utf-8")).hexdigest() != data["payload_sha256"]:
                raise serializers.ValidationError({"payload_sha256": "archive does not match the server export"})
            VihArchiveReceipt.objects.get_or_create(
                username=request.user.get_username(), article_id=data["article_id"],
                record_sha256=data["record_sha256"], chunker_version=data["chunker_version"],
                defaults={"payload_sha256": data["payload_sha256"]},
            )
            return Response({"verified": True})
        except DatabaseError:
            return _unavailable_response()
