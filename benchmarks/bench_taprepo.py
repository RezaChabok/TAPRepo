#!/usr/bin/env python3
"""Reproducible, synthetic local TAPRepo startup and lexical-search benchmark."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import resource
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "taprepo"
MAX_DOCUMENTS = 10_000


def percentile(values: list[float], quantile: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(quantile * len(ordered)) - 1)]


def run_command(
    args: list[str], env: dict[str, str], *, timeout: int = 180
) -> tuple[float, subprocess.CompletedProcess]:
    start = time.perf_counter()
    result = subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    return time.perf_counter() - start, result


def require_success(result: subprocess.CompletedProcess, command: str) -> None:
    if result.returncode:
        raise RuntimeError(
            f"{command} failed ({result.returncode}): {result.stderr.strip()}"
        )


def measure(documents: int, repetitions: int, scratch_root: Path) -> dict:
    scratch_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="taprepo-bench-", dir=scratch_root
    ) as directory:
        root = Path(directory)
        database = root / "bench.sqlite3"
        import_file = root / "documents.jsonl"
        env = os.environ.copy()
        env["TAPREPO_DB_PATH"] = str(database)
        env["SECRET_KEY"] = "synthetic-benchmark-only-key"

        startup_times = []
        for _ in range(min(repetitions, 30)):
            elapsed, result = run_command(["--help"], env)
            require_success(result, "taprepo --help")
            startup_times.append(elapsed)

        init_elapsed, result = run_command(["init", "--json"], env)
        require_success(result, "taprepo init")
        workspace_elapsed, result = run_command(
            ["workspace", "create", "--name", "synthetic-benchmark", "--json"], env
        )
        require_success(result, "taprepo workspace create")
        workspace_id = json.loads(result.stdout)["id"]

        with import_file.open("x", encoding="utf-8") as file:
            for index in range(documents):
                row = {
                    "schema_version": 1,
                    "record_type": "document",
                    "data": {
                        "title": f"Synthetic remediation note {index:05d}",
                        "source_type": "note",
                        "source_label": f"synthetic-{index:05d}.md",
                        "content": (
                            f"Record {index} describes benchmark remediation evidence. "
                            "SharedTokenBluewhale documents access-control review and safe validation.\n"
                        ),
                    },
                }
                file.write(
                    json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                )
        import_file.chmod(0o600)
        import_elapsed, result = run_command(
            ["import", str(import_file), "--workspace", str(workspace_id), "--json"],
            env,
            timeout=600,
        )
        require_success(result, "taprepo import synthetic JSONL")
        imported = json.loads(result.stdout)

        search_times = []
        score_types = set()
        retrieval_statuses = set()
        degraded_reasons = set()
        for _ in range(repetitions):
            elapsed, result = run_command(
                [
                    "search",
                    "SharedTokenBluewhale",
                    "--workspace",
                    str(workspace_id),
                    "--mode",
                    "lexical",
                    "--json",
                ],
                env,
                timeout=180,
            )
            require_success(result, "taprepo lexical search")
            response = json.loads(result.stdout)
            if response.get("status") not in {"ok", "degraded"} or not response.get(
                "sources"
            ):
                raise RuntimeError(
                    "Lexical-search benchmark returned no synthetic source results."
                )
            retrieval_statuses.add(response.get("status", "unknown"))
            degraded_reason = response.get("degraded_reason")
            if degraded_reason:
                degraded_reasons.add(degraded_reason)
            sample_score_types = {
                source.get("score_type", "unknown") for source in response["sources"]
            }
            if "unknown" in sample_score_types:
                raise RuntimeError(
                    "Lexical-search benchmark result omitted its score type."
                )
            score_types.update(sample_score_types)
            search_times.append(elapsed)

        if score_types == {"bm25"}:
            index_mode = "fts5_bm25"
        elif score_types == {"bounded_text_fallback"}:
            index_mode = "bounded_text_fallback"
        elif score_types:
            index_mode = "mixed_or_unrecognized"
        else:
            index_mode = "unknown"

        db_size = database.stat().st_size
        with closing(sqlite3.connect(database)) as connection:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
            document_count = connection.execute(
                "SELECT COUNT(*) FROM taprepo_document"
            ).fetchone()[0]
        if integrity != "ok" or document_count != documents:
            raise RuntimeError(
                "Benchmark database integrity or synthetic record count did not match."
            )

        return {
            "environment": {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "sqlite": sqlite3.sqlite_version,
                "cpu_count_reported": os.cpu_count(),
                "measurement_note": "Single CLI subprocess per sample; ru_maxrss reports max child RSS on this process platform.",
            },
            "workload": {
                "records_requested": documents,
                "records_verified": document_count,
                "search_repetitions": repetitions,
                "search_query": "SharedTokenBluewhale",
                "index_mode": index_mode,
                "score_types_observed": sorted(score_types),
                "search_statuses_observed": sorted(retrieval_statuses),
                "degraded_reasons_observed": sorted(degraded_reasons),
            },
            "measurements": {
                "help_seconds": {
                    "samples": len(startup_times),
                    "p50": percentile(startup_times, 0.50),
                    "p95": percentile(startup_times, 0.95),
                },
                "init_seconds": init_elapsed,
                "workspace_create_seconds": workspace_elapsed,
                "jsonl_import_seconds": import_elapsed,
                "search_cli_seconds": {
                    "samples": len(search_times),
                    "p50": percentile(search_times, 0.50),
                    "p95": percentile(search_times, 0.95),
                },
                "child_max_rss_kib": resource.getrusage(
                    resource.RUSAGE_CHILDREN
                ).ru_maxrss,
                "database_bytes": db_size,
                "integrity_check": integrity,
                "import_result": imported,
            },
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--documents",
        type=int,
        default=1000,
        help=f"synthetic note count (1–{MAX_DOCUMENTS})",
    )
    parser.add_argument(
        "--repetitions", type=int, default=30, help="search samples (5–200)"
    )
    parser.add_argument(
        "--scratch-dir",
        type=Path,
        default=Path(
            os.environ.get("TMPDIR", Path.home() / ".cache" / "taprepo-bench")
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="new JSON results file; existing files are not overwritten",
    )
    args = parser.parse_args()
    if not 1 <= args.documents <= MAX_DOCUMENTS:
        parser.error(f"--documents must be between 1 and {MAX_DOCUMENTS}")
    if not 5 <= args.repetitions <= 200:
        parser.error("--repetitions must be between 5 and 200")

    report = measure(
        args.documents, args.repetitions, args.scratch_dir.expanduser().absolute()
    )
    encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        output = args.output.expanduser().absolute()
        if output.exists() or output.is_symlink():
            parser.error("--output refuses to overwrite an existing file")
        if not output.parent.is_dir():
            parser.error("--output parent directory must already exist")
        descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(encoded)
    print(encoded, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
