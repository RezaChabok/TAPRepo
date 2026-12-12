import json
import time
from pathlib import Path

from django.db import connection
from django.test import TestCase

from rag_core.evaluation import evaluate_rankings, load_dataset

from Knowledge.models import Document
from Knowledge.services import (
    create_document,
    delete_document,
    search_documents,
    update_document,
)
from Workspace.models import Workspace


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
DATASET_PATH = REPOSITORY_ROOT / "benchmarks" / "datasets" / "knowledge-retrieval-v1.json"
LATENCY_REPEATS = 10


class SyntheticKnowledgeRetrievalBenchmarkTests(TestCase):
    def test_versioned_synthetic_workspace_fts5_baseline(self):
        dataset = load_dataset(DATASET_PATH)
        self.workspace = Workspace.objects.create(name="synthetic-evaluation-workspace")
        foreign_workspace = Workspace.objects.create(name="synthetic-evaluation-private")
        documents_by_id = {}
        latencies_ms = []

        for row in dataset["documents"]:
            if row["id"] == dataset["lifecycle"]["revise_document_id"]:
                document = create_document(
                    workspace=self.workspace,
                    title=row["title"],
                    content="OldBenchmarkRevisionToken is obsolete synthetic content.",
                    source_type=row["source_type"],
                    source_label=row["source_label"],
                )
                update_document(document, content=row["content"])
                document.refresh_from_db()
            else:
                document = create_document(
                    workspace=self.workspace,
                    title=row["title"],
                    content=row["content"],
                    source_type=row["source_type"],
                    source_label=row["source_label"],
                )
            documents_by_id[row["id"]] = document

        foreign_document = create_document(
            workspace=foreign_workspace,
            title="Private duplicate of Atlas authentication notes",
            content=dataset["documents"][0]["content"],
            source_type=Document.SourceType.REPORT,
            source_label="private/synthetic-auth.md",
        )
        retired_id = dataset["lifecycle"]["delete_document_id"]
        delete_document(documents_by_id[retired_id])

        self.assertEqual(search_documents(self.workspace, "OldBenchmarkRevisionToken"), [])
        self.assertEqual(search_documents(self.workspace, "ObsoleteBenchmarkNeedle"), [])

        stable_id_by_pk = {
            document.pk: stable_id
            for stable_id, document in documents_by_id.items()
            if stable_id != retired_id
        }
        rankings = {}
        for query in dataset["queries"]:
            results = search_documents(self.workspace, query["text"], limit=10)
            for _ in range(LATENCY_REPEATS):
                started = time.perf_counter()
                search_documents(self.workspace, query["text"], limit=10)
                latencies_ms.append((time.perf_counter() - started) * 1000)
            result_ids = []
            for result in results:
                self.assertNotEqual(result["document_id"], foreign_document.pk)
                self.assertIn(result["document_id"], stable_id_by_pk)
                current = documents_by_id[stable_id_by_pk[result["document_id"]]]
                self.assertEqual(result["revision_id"], current.revisions.get(number=current.current_revision).pk)
                result_ids.append(stable_id_by_pk[result["document_id"]])
            rankings[query["id"]] = result_ids

        with connection.cursor() as cursor:
            cursor.execute("PRAGMA integrity_check")
            integrity = cursor.fetchone()[0]

        report = evaluate_rankings(dataset, rankings, ks=(1, 3, 5))
        report["latency_ms"] = {
            "mean": sum(latencies_ms) / len(latencies_ms),
            "p95": sorted(latencies_ms)[max(0, int(len(latencies_ms) * 0.95 + 0.5) - 1)],
            "samples": len(latencies_ms),
        }
        report["sqlite_integrity"] = integrity
        report["workspace_isolation"] = "ok"
        report["revision_and_deletion"] = "ok"

        self.assertEqual(integrity, "ok")
        self.assertEqual(foreign_document.workspace_id, foreign_workspace.pk)
        self.assertGreater(report["answerable_count"], 0)
        self.assertGreater(report["unanswerable_count"], 0)
        self.assertEqual(len(rankings), len(dataset["queries"]))
        summary = {
            "dataset_id": report["dataset_id"],
            "version": report["version"],
            "query_count": report["query_count"],
            "answerable_count": report["answerable_count"],
            "unanswerable_count": report["unanswerable_count"],
            "metrics": report["metrics"],
            "by_category": {
                category: result["metrics"]
                for category, result in report["by_category"].items()
            },
            "latency_ms": report["latency_ms"],
            "sqlite_integrity": report["sqlite_integrity"],
            "workspace_isolation": report["workspace_isolation"],
            "revision_and_deletion": report["revision_and_deletion"],
        }
        print("\nKnowledge retrieval baseline (synthetic only):")
        print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
