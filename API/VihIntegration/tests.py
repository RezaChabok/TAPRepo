from django.test import TestCase
from django.db import connection

from .ingest import ingest_articles, resolve_citations, search_articles


class RetrievalTests(TestCase):
    def article(self, key, text):
        return dict(article_id=key, title=key, source="fixture",
                    url=f"https://example.org/{key}", text=text)

    def test_limit_counts_distinct_articles(self):
        ingest_articles([
            self.article("first", "امنیت " * 8000),
            self.article("second", "امنیت " + "نمونه " * 395),
        ])
        self.assertEqual(
            {r["article_id"] for r in search_articles("امنیت", limit=2)},
            {"first", "second"},
        )

    def test_versioned_citation_survives_revision(self):
        ingest_articles([self.article("first", "متن قدیمی امنیت")])
        result, = search_articles("امنیت")
        reference = {field: result[field] for field in ("article_id", "chunk_id", "record_sha256", "chunker_version")}
        ingest_articles([self.article("first", "متن تازه امنیت")])
        self.assertEqual(resolve_citations([reference])[0]["excerpt"], "متن قدیمی امنیت")

    def test_incompatible_index_requires_explicit_rebuild(self):
        from django.core.management import call_command
        from .ingest import VihRAGStoreError

        ingest_articles([self.article("first", "امنیت")])
        with connection.cursor() as cursor:
            cursor.execute("UPDATE taprepo_vih_fts_meta SET value = '0'")
        with self.assertRaises(VihRAGStoreError):
            search_articles("امنیت")
        call_command("rebuild_vih_fts", verbosity=0)
        self.assertEqual(len(search_articles("امنیت")), 1)

    def test_api_reference_preserves_version(self):
        from .agent_api import CitationReferenceSerializer

        citation = {"article_id": "first", "chunk_id": "first#chunk-1",
                    "record_sha256": "a" * 64, "chunker_version": "v1"}
        serializer = CitationReferenceSerializer(data=citation)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(dict(serializer.validated_data), citation)

    def test_explicit_replay_and_late_event_preserve_current_version(self):
        from .ingest import ingest_events

        new = dict(source="vih", article_id="first", sequence=2, operation="upsert",
                   article=self.article("first", "new marker"))
        old = {**new, "sequence": 1, "article": self.article("first", "old marker")}
        self.assertEqual(ingest_events([new]), ["applied"])
        self.assertEqual(ingest_events([new]), ["applied"])
        self.assertEqual(ingest_events([old]), ["stale"])
        deleted = dict(source="vih", article_id="first", sequence=3, operation="delete")
        self.assertEqual(ingest_events([deleted]), ["applied"])
        self.assertEqual(search_articles("marker"), [])
        self.assertEqual(ingest_events([old]), ["stale"])

    def test_change_cursor_and_verified_receipt(self):
        import hashlib
        import json

        from django.contrib.auth import get_user_model
        from rest_framework.test import APIRequestFactory, force_authenticate
        from .api import VihArchiveReceiptAPI, VihChangesAPI, export_record
        from .ingest import ingest_events
        from .models import VihArticle

        factory = APIRequestFactory()
        user = get_user_model().objects.create_user(username="archiver")
        event = dict(source="vih", article_id="first", sequence=1, operation="upsert",
                     article=self.article("first", "fixture text"))
        ingest_events([event])
        record = export_record(VihArticle.objects.get(pk="first"))
        record.pop("updated_at")
        encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        data = {key: record[key] for key in ("article_id", "record_sha256", "chunker_version")}
        data["payload_sha256"] = hashlib.sha256(encoded.encode()).hexdigest()
        request = factory.post("/", data, format="json")
        force_authenticate(request, user=user)
        self.assertEqual(VihArchiveReceiptAPI.as_view()(request).data, {"verified": True})

        request = factory.get("/", {"limit": 1})
        force_authenticate(request, user=user)
        first = VihChangesAPI.as_view()(request).data
        self.assertEqual(first["results"][0]["operation"], "upsert")
        ingest_events([{**event, "sequence": 2, "operation": "delete", "article": None}])
        request = factory.get("/", {"after": first["next_cursor"]})
        force_authenticate(request, user=user)
        self.assertEqual(VihChangesAPI.as_view()(request).data["results"][0]["operation"], "delete")
