"""Narrow machine-to-machine API for VIH's public threat-intelligence feed."""

import hmac

from decouple import config
from rest_framework import serializers, status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .ingest import (
    MAX_ARTICLE_BYTES,
    MAX_INGEST_BYTES,
    MAX_INGEST_ITEMS,
    VihRAGStoreError,
    canonicalize_article_url,
    ingest_articles,
)


class VihArticleIngestSerializer(serializers.Serializer):
    article_id = serializers.RegexField(r"^[A-Za-z0-9._:-]{1,128}$", max_length=128)
    title = serializers.CharField(max_length=500, allow_blank=False)
    source = serializers.CharField(max_length=200, allow_blank=False)
    url = serializers.CharField(max_length=2048, allow_blank=False)
    published_at = serializers.CharField(max_length=64, allow_blank=True, required=False, default="")
    text = serializers.CharField(allow_blank=False, trim_whitespace=False)

    def validate_title(self, value):
        value = value.strip()
        if not value or "\x00" in value:
            raise serializers.ValidationError("title must contain 1–500 characters")
        return value

    def validate_source(self, value):
        value = value.strip()
        if not value or any(character in value for character in "\r\n\t"):
            raise serializers.ValidationError("source must contain a single line")
        return value

    def validate_url(self, value):
        try:
            return canonicalize_article_url(value.strip())
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc

    def validate_text(self, value):
        if "\x00" in value or not value.strip():
            raise serializers.ValidationError("text must be non-empty UTF-8 text without NUL characters")
        try:
            size = len(value.encode("utf-8", errors="strict"))
        except UnicodeEncodeError as exc:
            raise serializers.ValidationError("text must be valid UTF-8") from exc
        if size > MAX_ARTICLE_BYTES:
            raise serializers.ValidationError(f"text exceeds the {MAX_ARTICLE_BYTES}-byte limit")
        return value

    def validate_published_at(self, value):
        if any(not character.isprintable() and character not in "\t" for character in value):
            raise serializers.ValidationError("published_at must contain printable characters")
        return value


class VihArticleBatchSerializer(serializers.Serializer):
    articles = serializers.ListField(
        child=VihArticleIngestSerializer(),
        min_length=1,
        max_length=MAX_INGEST_ITEMS,
    )

    def validate_articles(self, articles):
        identifiers = [article["article_id"] for article in articles]
        if len(set(identifiers)) != len(identifiers):
            raise serializers.ValidationError("article_id values must be unique within a batch")
        body_bytes = sum(len(article["text"].encode("utf-8")) for article in articles)
        if body_bytes > MAX_INGEST_BYTES:
            raise serializers.ValidationError(f"batch text exceeds the {MAX_INGEST_BYTES}-byte limit")
        return articles


class VihIngestTokenPermission(BasePermission):
    """Allow only the dedicated VIH sync token to write the global corpus."""

    def has_permission(self, request, view):
        expected = str(config("VIH_INGEST_TOKEN", default="")).strip()
        supplied = request.headers.get("X-VIH-Ingest-Token", "").strip()
        return len(expected) >= 32 and bool(supplied) and hmac.compare_digest(supplied, expected)


class VihIngestAPI(APIView):
    authentication_classes = []
    permission_classes = [VihIngestTokenPermission]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "vih_ingest"
    serializer_class = VihArticleBatchSerializer

    def post(self, request):
        if isinstance(request.data, dict) and "events" in request.data:
            try:
                from .ingest import ingest_events

                if set(request.data) != {"events"}:
                    raise ValueError("events must be the only top-level field")
                return Response({"results": ingest_events(request.data["events"])})
            except ValueError as exc:
                raise serializers.ValidationError({"events": str(exc)}) from exc
            except VihRAGStoreError:
                return Response({"code": "vih_store_unavailable"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            result = ingest_articles(serializer.validated_data["articles"])
        except ValueError as exc:
            raise serializers.ValidationError({"articles": str(exc)}) from exc
        except VihRAGStoreError:
            return Response(
                {"code": "vih_store_unavailable", "detail": "The central VIH RAG store is unavailable."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(result, status=status.HTTP_200_OK)
