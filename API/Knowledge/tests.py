import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from rag_core.normalization import normalize_search_text as shared_normalize_search_text

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from Parameter.models import Parameter
from Parameter.models import Site as ParameterSite
from Parameter.models import Type as ParameterType
from Target.models import Site as TargetSite
from Target.models import Subdomain, Target
from Workspace.models import Workspace

from Knowledge.models import Document
from Knowledge.services import (
    MAX_DOCUMENT_BYTES,
    SearchUnavailable,
    create_document,
    delete_document,
    rebuild_lexical_index,
    search_documents,
    update_document,
)
import Knowledge.services as knowledge_services
from taprepo_jsonl import ImportExportError, import_jsonl


class KnowledgeServiceTests(TestCase):
    def setUp(self):
        self.workspace = Workspace.objects.create(name="knowledge-one")
        self.other_workspace = Workspace.objects.create(name="knowledge-two")

    def test_search_normalizer_is_the_shared_core_implementation(self):
        self.assertIs(knowledge_services.normalize_search_text, shared_normalize_search_text)

    def test_jsonl_document_import_uses_a_bounded_sql_budget(self):
        rows = [
            {
                "schema_version": 1,
                "record_type": "document",
                "data": {
                    "title": f"Import budget note {index}",
                    "source_type": "note",
                    "source_label": f"budget-{index}.md",
                    "content": f"Unique import-budget evidence {index}.",
                },
            }
            for index in range(10)
        ]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "documents.jsonl"
            source.write_text(
                "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows),
                encoding="utf-8",
            )
            with CaptureQueriesContext(connection) as captured:
                result = import_jsonl(source, self.workspace)

        self.assertEqual(result["records"], 10)
        self.assertLessEqual(
            len(captured), 75, msg=f"import issued {len(captured)} SQL statements"
        )

    def test_jsonl_target_conflict_modes_error_skip_and_replace(self):
        target = Target.objects.create(
            workspace=self.workspace,
            address="conflict-target.example",
            name="original",
        )
        old_subdomain = Subdomain.objects.create(address="old.conflict-target.example")
        target.subdomains.add(old_subdomain)
        old_site = TargetSite.objects.create(
            workspace=self.workspace,
            address="old-site.conflict-target.example",
        )
        foreign_site = TargetSite.objects.create(
            workspace=self.other_workspace,
            address="foreign-site.conflict-target.example",
        )
        target.SubSite.add(old_site, foreign_site)
        row = {
            "schema_version": 1,
            "record_type": "target",
            "data": {
                "address": "conflict-target.example",
                "name": "replacement",
                "subdomains": ["new.conflict-target.example"],
                "sites": [],
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "target.jsonl"
            source.write_text(json.dumps(row) + "\n", encoding="utf-8")

            with self.assertRaises(ImportExportError):
                import_jsonl(source, self.workspace, on_conflict="error")
            skipped = import_jsonl(source, self.workspace, on_conflict="skip")
            target.refresh_from_db()
            self.assertEqual(target.name, "original")
            self.assertEqual(
                list(target.subdomains.values_list("address", flat=True)),
                [old_subdomain.address],
            )
            self.assertEqual(
                set(target.SubSite.values_list("address", flat=True)),
                {old_site.address, foreign_site.address},
            )
            self.assertEqual(skipped["skipped_records"], 1)

            replaced = import_jsonl(source, self.workspace, on_conflict="replace")

        target.refresh_from_db()
        self.assertEqual(target.name, "replacement")
        self.assertEqual(
            list(target.subdomains.values_list("address", flat=True)),
            ["new.conflict-target.example"],
        )
        self.assertEqual(
            set(
                target.SubSite.filter(workspace=self.workspace).values_list(
                    "address", flat=True
                )
            ),
            set(),
        )
        self.assertEqual(
            list(
                target.SubSite.filter(workspace=self.other_workspace).values_list(
                    "address", flat=True
                )
            ),
            [foreign_site.address],
        )
        self.assertEqual(replaced["written_by_type"]["target"], 1)

    def test_jsonl_parameter_conflict_modes_error_skip_and_replace(self):
        parameter = Parameter.objects.create(
            workspace=self.workspace, name="conflict_parameter"
        )
        old_site = ParameterSite.objects.create(
            workspace=self.workspace, address="old-parameter.example"
        )
        foreign_site = ParameterSite.objects.create(
            workspace=self.other_workspace,
            address="foreign-parameter.example",
        )
        old_type = ParameterType.objects.create(name="old-type")
        parameter.site.add(old_site, foreign_site)
        parameter.type.add(old_type)
        row = {
            "schema_version": 1,
            "record_type": "parameter",
            "data": {
                "name": "conflict_parameter",
                "sites": ["new-parameter.example"],
                "types": ["new-type"],
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "parameter.jsonl"
            source.write_text(json.dumps(row) + "\n", encoding="utf-8")

            with self.assertRaises(ImportExportError):
                import_jsonl(source, self.workspace, on_conflict="error")
            skipped = import_jsonl(source, self.workspace, on_conflict="skip")
            self.assertEqual(
                set(parameter.site.values_list("address", flat=True)),
                {old_site.address, foreign_site.address},
            )
            self.assertEqual(
                list(parameter.type.values_list("name", flat=True)), [old_type.name]
            )
            self.assertEqual(skipped["skipped_records"], 1)

            replaced = import_jsonl(source, self.workspace, on_conflict="replace")

        self.assertEqual(
            set(
                parameter.site.filter(workspace=self.workspace).values_list(
                    "address", flat=True
                )
            ),
            {"new-parameter.example"},
        )
        self.assertEqual(
            list(
                parameter.site.filter(workspace=self.other_workspace).values_list(
                    "address", flat=True
                )
            ),
            [foreign_site.address],
        )
        self.assertEqual(
            list(parameter.type.values_list("name", flat=True)), ["new-type"]
        )
        self.assertEqual(replaced["written_by_type"]["parameter"], 1)

    def test_jsonl_conflict_error_rolls_back_earlier_records(self):
        existing = Target.objects.create(
            workspace=self.workspace,
            address="already-there.example",
            name="original",
        )
        rows = [
            {
                "schema_version": 1,
                "record_type": "target",
                "data": {"address": "new-before-conflict.example"},
            },
            {
                "schema_version": 1,
                "record_type": "target",
                "data": {"address": existing.address, "name": "changed"},
            },
        ]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "conflicts.jsonl"
            source.write_text(
                "".join(json.dumps(row) + "\n" for row in rows),
                encoding="utf-8",
            )

            with self.assertRaises(ImportExportError):
                import_jsonl(source, self.workspace, on_conflict="error")

        existing.refresh_from_db()
        self.assertEqual(existing.name, "original")
        self.assertFalse(
            Target.objects.filter(
                workspace=self.workspace, address="new-before-conflict.example"
            ).exists()
        )

    def test_search_returns_scoped_citation_to_current_revision(self):
        document = create_document(
            workspace=self.workspace,
            title="Access control notes",
            content="Review the authorization boundary before deploying this change.",
            source_type=Document.SourceType.NOTE,
            source_label="review-notes.md",
        )
        create_document(
            workspace=self.other_workspace,
            title="Private access control notes",
            content="Review the authorization boundary before deploying this change.",
            source_type=Document.SourceType.REPORT,
            source_label="private-report.md",
        )

        results = search_documents(self.workspace, "authorization boundary", limit=5)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["document_id"], document.pk)
        self.assertEqual(results[0]["revision_id"], document.revisions.get().pk)
        self.assertEqual(results[0]["source_label"], "review-notes.md")
        self.assertIn("authorization", results[0]["excerpt"].lower())

    def test_title_only_search_normalizes_arabic_persian_variants(self):
        document = create_document(
            workspace=self.workspace,
            title="یادداشت دسترسي كاربر",
            content="The body covers unrelated network inventory details.",
        )

        results = search_documents(self.workspace, "دسترسی کاربر")

        self.assertEqual([row["document_id"] for row in results], [document.pk])

    def test_title_only_result_excerpt_cites_matched_title(self):
        create_document(
            workspace=self.workspace,
            title="CitationTitleMarker",
            content="The body is unrelated and contains no title terms at all.",
        )

        results = search_documents(self.workspace, "CitationTitleMarker")

        self.assertEqual(len(results), 1)
        self.assertIn("CitationTitleMarker", results[0]["excerpt"])

    def test_bounded_fallback_title_only_excerpt_cites_matched_title(self):
        create_document(
            workspace=self.workspace,
            title="FallbackTitleMarker",
            content="The body is unrelated and contains no title terms at all.",
        )

        with patch("Knowledge.services.ensure_fts_index", return_value=False):
            results = search_documents(self.workspace, "FallbackTitleMarker")

        self.assertEqual(len(results), 1)
        self.assertIn("FallbackTitleMarker", results[0]["excerpt"])

    def test_fallback_enforces_byte_budget_without_fetching_all_documents(self):
        class Cursor:
            def __init__(self):
                self.rows = [
                    (1, "first", "note", "first.md", 1, 1, "x" * (3 * 1024 * 1024)),
                    (2, "second", "note", "second.md", 2, 1, "y" * (2 * 1024 * 1024)),
                    (3, "third", "note", "third.md", 3, 1, "z"),
                ]
                self.offset = 0
                self.fetchall_called = False

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, sql, params=()):
                return None

            def fetchone(self):
                return 3, 5 * 1024 * 1024

            def fetchmany(self, size):
                rows = self.rows[self.offset : self.offset + size]
                self.offset += len(rows)
                return rows

            def fetchall(self):
                self.fetchall_called = True
                return self.rows

        cursor = Cursor()
        with (
            patch("Knowledge.services.ensure_fts_index", return_value=False),
            patch("Knowledge.services.connection.cursor", return_value=cursor),
            self.assertRaises(SearchUnavailable),
        ):
            search_documents(self.workspace, "needle")

        self.assertFalse(cursor.fetchall_called)
        self.assertEqual(cursor.offset, 0)

    def test_fallback_excerpt_offsets_map_nfkc_expansions_and_removed_joiners(self):
        expansion = create_document(
            workspace=self.workspace,
            title="Expansion offsets",
            content=("\ufb03" * 500) + " ExpansionOffsetMarker is the matching text.",
        )
        joiner = create_document(
            workspace=self.workspace,
            title="Joiner offsets",
            content=("x\u200d" * 300) + " JoinerOffsetMarker is the matching text.",
        )

        with patch("Knowledge.services.ensure_fts_index", return_value=False):
            expansion_results = search_documents(
                self.workspace, "ExpansionOffsetMarker"
            )
            joiner_results = search_documents(self.workspace, "JoinerOffsetMarker")

        self.assertEqual(
            [row["document_id"] for row in expansion_results], [expansion.pk]
        )
        self.assertIn("ExpansionOffsetMarker", expansion_results[0]["excerpt"])
        self.assertEqual([row["document_id"] for row in joiner_results], [joiner.pk])
        self.assertIn("JoinerOffsetMarker", joiner_results[0]["excerpt"])

    def test_unversioned_index_requires_explicit_maintenance(self):
        document = create_document(
            workspace=self.workspace,
            title="یادداشت دسترسي كاربر",
            content="The body covers unrelated network inventory details.",
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE taprepo_knowledge_fts SET title=%s WHERE document_id=%s",
                [document.title, str(document.pk)],
            )
            cursor.execute("DROP TABLE IF EXISTS taprepo_knowledge_fts_meta")

        with self.assertRaises(SearchUnavailable):
            search_documents(self.workspace, "دسترسی کاربر")
        self.assertTrue(rebuild_lexical_index()["available"])
        results = search_documents(self.workspace, "دسترسی کاربر")

        self.assertEqual([row["document_id"] for row in results], [document.pk])

    def test_update_hides_old_revision_and_returns_new_revision_citation(self):
        document = create_document(
            workspace=self.workspace,
            title="Revision test",
            content="UniqueAlphaToken is the initial evidence.",
        )
        update_document(document, content="UniqueBetaToken is the corrected evidence.")

        self.assertEqual(search_documents(self.workspace, "UniqueAlphaToken"), [])
        results = search_documents(self.workspace, "UniqueBetaToken")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["revision"], 2)
        self.assertEqual(document.revisions.count(), 2)

    def test_delete_removes_document_from_search(self):
        document = create_document(
            workspace=self.workspace,
            title="Deletion test",
            content="UniqueDeleteMarker remains searchable until deletion.",
        )
        delete_document(document)
        self.assertFalse(Document.objects.filter(pk=document.pk).exists())
        self.assertEqual(search_documents(self.workspace, "UniqueDeleteMarker"), [])

    def test_search_normalizes_persian_yeh_kaf_and_zero_width_joiner(self):
        create_document(
            workspace=self.workspace,
            title="یادداشت کنترل دسترسی",
            content="کنترل دسترسی کاربر با جداسازی نقش‌ها بررسی می‌شود.",
        )

        results = search_documents(self.workspace, "کنترل دسترسي كاربر")

        self.assertEqual(len(results), 1)

    def test_search_rejects_empty_query_and_unbounded_result_limit(self):
        with self.assertRaises(ValueError):
            search_documents(self.workspace, "   ")
        with self.assertRaises(ValueError):
            search_documents(self.workspace, "terms", limit=51)

    def test_document_size_is_bounded_before_persistence(self):
        before = Document.objects.count()
        with self.assertRaises(ValueError):
            create_document(
                workspace=self.workspace,
                title="too large",
                content="x" * (MAX_DOCUMENT_BYTES + 1),
            )
        self.assertEqual(Document.objects.count(), before)

    def test_bounded_text_fallback_returns_only_authorized_sources(self):
        document = create_document(
            workspace=self.workspace,
            title="Fallback note",
            content="fallback-specific evidence",
        )
        create_document(
            workspace=self.other_workspace,
            title="Other scope",
            content="fallback-specific evidence",
        )
        with patch("Knowledge.services.ensure_fts_index", return_value=False):
            results = search_documents(self.workspace, "fallback-specific")

        self.assertEqual([row["document_id"] for row in results], [document.pk])
        self.assertEqual(results[0]["score_type"], "bounded_text_fallback")

    def test_rebuild_restores_missing_lexical_rows(self):
        document = create_document(
            workspace=self.workspace,
            title="Rebuild note",
            content="IndexRebuildMarker is source text.",
        )
        rebuild_lexical_index(self.workspace)
        results = search_documents(self.workspace, "IndexRebuildMarker")
        self.assertEqual([row["document_id"] for row in results], [document.pk])


if __name__ == "__main__":
    import unittest

    unittest.main()
