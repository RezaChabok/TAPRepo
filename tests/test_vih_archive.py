import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations/mcp-server"))
from vih_semantic import archive_version, load_archived_version, VihSemanticError


class ArchiveTests(unittest.TestCase):
    def test_two_revisions_survive_without_vector_database(self):
        with tempfile.TemporaryDirectory() as directory:
            index = Path(directory) / "vectors.sqlite3"
            with patch.dict(os.environ, {"TAPREPO_VIH_INDEX_PATH": str(index)}):
                record = {"article_id": "article", "record_sha256": "a" * 64,
                          "chunker_version": "v1", "chunks": [{"text": "old"}]}
                archive_version(record)
                archive_version({**record, "record_sha256": "b" * 64, "chunks": [{"text": "new"}]})
                self.assertEqual(load_archived_version("article", "a" * 64, "v1"), record)
                self.assertFalse(index.exists())
                with self.assertRaises(VihSemanticError):
                    archive_version({**record, "chunks": [{"text": "different"}]})

    def test_archive_search_finds_persian_without_model_or_vectors(self):
        from vih_semantic import search_archived_versions

        with tempfile.TemporaryDirectory() as directory:
            index = Path(directory) / "offline.sqlite3"
            with patch.dict(os.environ, {"TAPREPO_VIH_INDEX_PATH": str(index)}):
                article = {"article_id": "example", "record_sha256": "a" * 64,
                           "chunker_version": "v1", "title": "نمونه",
                           "chunks": [{"text": "كنترل دسترسي كاربر"}]}
                archive_version(article)
                archive_version({**article, "record_sha256": "b" * 64,
                                 "chunks": [{"text": "English follow-up"}]})
                response = search_archived_versions("دسترسی کاربر")
                self.assertEqual([row["record_sha256"] for row in response["results"]], ["a" * 64])
                self.assertFalse(index.exists())
