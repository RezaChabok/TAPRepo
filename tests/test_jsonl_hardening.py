import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from taprepo_jsonl import (
    MAX_JSONL_LINE_BYTES,
    ImportExportError,
    _iter_import_records,
)


class _ReadlineGuard:
    def __init__(self, file, read_sizes):
        self.file = file
        self.read_sizes = read_sizes

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return self.file.__exit__(*exc_info)

    def __iter__(self):
        return self

    def __next__(self):
        line = self.readline()
        if not line:
            raise StopIteration
        return line

    def readline(self, size=-1):
        self.read_sizes.append(size)
        return self.file.readline(size)

    def __getattr__(self, name):
        return getattr(self.file, name)


class JSONLBoundedReadTests(unittest.TestCase):
    def test_oversized_line_is_rejected_after_a_bounded_read(self):
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "oversized.jsonl"
            input_path.write_bytes(b"x" * (MAX_JSONL_LINE_BYTES + 10) + b"\n")
            read_sizes = []
            real_fdopen = os.fdopen

            def guarded_fdopen(descriptor, mode):
                return _ReadlineGuard(real_fdopen(descriptor, mode), read_sizes)

            with (
                patch("taprepo_jsonl.os.fdopen", side_effect=guarded_fdopen),
                self.assertRaises(ImportExportError),
            ):
                list(_iter_import_records(input_path))

        self.assertTrue(read_sizes)
        self.assertTrue(
            all(0 < size <= MAX_JSONL_LINE_BYTES + 1 for size in read_sizes),
            msg=f"reader used unbounded readline sizes: {read_sizes}",
        )

    def test_export_list_builder_stops_before_consuming_unbounded_tail(self):
        from taprepo_jsonl import _jsonl_row, _JsonlSizeBudget

        consumed = []

        def values():
            for marker, value in (
                ("first", "a" * 200_000),
                ("overflow", "b" * 400_000),
                ("unvisited", "c"),
            ):
                consumed.append(marker)
                yield value

        data = {"name": "parameter"}
        budget = _JsonlSizeBudget(_jsonl_row("parameter", data))

        with self.assertRaises(ImportExportError):
            budget.add_list(data, "sites", values())

        self.assertEqual(consumed, ["first", "overflow"])
        self.assertEqual(len(data["sites"]), 1)

    def test_parameter_associations_use_line_budget_not_relation_count_limit(self):
        script = """
from django.conf import settings
settings.configure(
    DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
    INSTALLED_APPS=(
        "django.contrib.auth", "django.contrib.contenttypes", "Workspace",
        "Target", "Parameter", "Knowledge", "rest_framework",
    ),
    SECRET_KEY="synthetic-test-only",
    TAPREPO_ARTIFACT_ROOT="/tmp/taprepo-unused-test-artifacts",
)
import django
django.setup()
from taprepo_jsonl import MAX_RELATIONS_PER_TARGET, _validate_parameter
associations = [f"association-{i}" for i in range(MAX_RELATIONS_PER_TARGET + 1)]
validated = _validate_parameter({"name": "parameter", "sites": associations, "types": associations})
assert len(validated["sites"]) == MAX_RELATIONS_PER_TARGET + 1
assert len(validated["types"]) == MAX_RELATIONS_PER_TARGET + 1
"""
        env = os.environ.copy()
        for name in (
            "DJANGO_SETTINGS_MODULE",
            "TAPREPO_DB_PATH",
            "DATABASE_URL",
            "SECRET_KEY",
        ):
            env.pop(name, None)
        env["PYTHONPATH"] = os.pathsep.join((str(REPOSITORY_ROOT / "API"), str(REPOSITORY_ROOT)))
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPOSITORY_ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_import_open_is_nonblocking_when_regular_input_becomes_fifo(self):
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "fifo-race.jsonl"
            input_path.write_text("placeholder\n", encoding="utf-8")
            real_open = os.open
            opened = False

            def replace_with_fifo(path, flags, *args, **kwargs):
                nonlocal opened
                if Path(path) == input_path:
                    input_path.unlink()
                    os.mkfifo(input_path)
                    opened = True
                    self.assertTrue(flags & getattr(os, "O_NONBLOCK", 0))
                return real_open(path, flags, *args, **kwargs)

            with (
                patch("taprepo_jsonl.os.open", side_effect=replace_with_fifo),
                self.assertRaises(ImportExportError),
            ):
                list(_iter_import_records(input_path))

            self.assertTrue(opened)

    def test_export_record_limit_is_checked_before_serialization(self):
        from taprepo_jsonl import _write_atomic_jsonl

        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "too-many.jsonl"
            rows = [
                {
                    "schema_version": 1,
                    "record_type": "parameter",
                    "data": {"name": "first"},
                },
                {
                    "schema_version": 1,
                    "record_type": "parameter",
                    "data": {"name": "overflow"},
                },
            ]
            with (
                patch("taprepo_jsonl.MAX_EXPORT_RECORDS", 1, create=True),
                patch("taprepo_jsonl.json.dumps", wraps=json.dumps) as dumps,
                self.assertRaises(ImportExportError),
            ):
                _write_atomic_jsonl(output_path, iter(rows))

            self.assertEqual(dumps.call_count, 1)
            self.assertFalse(output_path.exists())
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_export_byte_and_document_line_budgets_precede_serialization(self):
        from taprepo_jsonl import _write_atomic_jsonl

        row = {
            "schema_version": 1,
            "record_type": "document",
            "data": {"content": "x" * 128},
        }
        limit_cases = (
            ("MAX_EXPORT_BYTES", 32, "oversized-file.jsonl"),
            ("MAX_JSONL_LINE_BYTES", 32, "oversized-document.jsonl"),
        )
        with tempfile.TemporaryDirectory() as directory:
            for constant, limit, filename in limit_cases:
                with self.subTest(constant=constant):
                    output_path = Path(directory) / filename
                    with (
                        patch(f"taprepo_jsonl.{constant}", limit),
                        patch("taprepo_jsonl.json.dumps", wraps=json.dumps) as dumps,
                        self.assertRaises(ImportExportError),
                    ):
                        _write_atomic_jsonl(output_path, [row])

                    self.assertEqual(dumps.call_count, 0)
                    self.assertFalse(output_path.exists())
                    self.assertEqual(list(Path(directory).iterdir()), [])

    def test_export_cleans_temporary_file_when_private_mode_setup_fails(self):
        from taprepo_jsonl import _write_atomic_jsonl

        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "mode-failure.jsonl"
            created = []
            real_mkstemp = tempfile.mkstemp

            def remember_temp(*args, **kwargs):
                descriptor, name = real_mkstemp(*args, **kwargs)
                created.append((descriptor, Path(name)))
                return descriptor, name

            with (
                patch("taprepo_jsonl.tempfile.mkstemp", side_effect=remember_temp),
                patch(
                    "taprepo_jsonl.os.fchmod", side_effect=PermissionError("synthetic")
                ),
                self.assertRaises(PermissionError),
            ):
                _write_atomic_jsonl(output_path, [])

            self.assertEqual(len(created), 1)
            descriptor, temp_path = created[0]
            try:
                os.close(descriptor)
            except OSError:
                pass
            self.assertFalse(temp_path.exists())
            self.assertFalse(output_path.exists())
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_record_count_limit_is_checked_before_decoding_overflow_row(self):
        row = {
            "schema_version": 1,
            "record_type": "parameter",
            "data": {"name": "first", "sites": [], "types": []},
        }
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "record-limit.jsonl"
            input_path.write_text(
                json.dumps(row) + "\nnot-json-and-must-not-be-decoded\n",
                encoding="utf-8",
            )
            with (
                patch("taprepo_jsonl.MAX_IMPORT_RECORDS", 1),
                patch(
                    "taprepo_jsonl._validate_parameter", side_effect=lambda data: data
                ),
                patch("taprepo_jsonl.json.loads", wraps=json.loads) as loads,
            ):
                records = _iter_import_records(input_path)
                self.assertEqual(next(records), ("parameter", row["data"]))
                with self.assertRaisesRegex(ImportExportError, "more than 1 records"):
                    next(records)

        self.assertEqual(loads.call_count, 1)


if __name__ == "__main__":
    unittest.main()
