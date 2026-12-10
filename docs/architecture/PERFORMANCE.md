# Performance measurements and targets

Measurement coverage: 2026-12-08 paired synthetic comparison; 2026-12-09 current-source repeats, including the final post-hardening run.

This file distinguishes current synthetic evidence from the original application: the original application did not start during the baseline audit, so no original-app performance baseline exists. The initial-v2 and post-optimization comparison is between two synthetic runs of the same TAPRepo benchmark harness, not a production or original-app comparison.

## Environment and caveats

- Linux x86_64, CPython 3.14.9, SQLite 3.53.1, four CPUs reported.
- The initial-v2 runs used Linux kernel 7.3.7; post-optimization runs used 7.3.8. The minor kernel change and run-to-run variance limit causal attribution.
- No memory/CPU cgroup limits were imposed. These were not constrained-resource tests.
- The CLI benchmark uses fresh synthetic databases, verifies document count and `PRAGMA integrity_check`, and performs 30 CLI search subprocesses. CLI search timing includes process startup.
- `ru_maxrss` is a child-process lifetime maximum, not a sampled process-tree total.
- The JSONL safety limit remains 10,000 records per import transaction. No 100,000-record multi-batch run was completed.

Raw measurements are stored under `benchmarks/results/`; see `BASELINE.md` for the full comparison table and reproduction commands.

## Acceptance-target status

| Target | Observed evidence | Status |
|---|---|---|
| Base CLI peak RSS <=64 MiB | Latest post-hardening child `ru_maxrss`: 69,568 KiB (67.9 MiB) at 10k; process-tree RSS was not sampled. | Not met by the measured child peak; process-tree value unknown. |
| CLI help startup <=150 ms | Latest p95: 172.4 ms (30 samples); earlier 10k repeat p95: 106.4 ms. | Not met on the latest run; earlier run met on this Linux host/workload. |
| Database command startup <=1 s | One valid-workspace `target list` process sample: 579.6 ms. No percentile distribution. | Preliminary; not a robust latency guarantee. |
| Exact structured-query service p95 <=50 ms | No exact-query service benchmark was run. | Unverified. |
| Lexical service-only search p95 <=200 ms | Direct `search_documents` on 10,000 synthetic documents: p50 26.8 ms, p95 29.3 ms, 30 samples after one warmup; five results and four SQL statements per call. | Met for this synthetic workload only. |
| 10k JSONL import: investigate <=20 s | Same-harness initial-v2 result 46.500 s; post-opt result 27.071 s; latest 10k run 28.044 s. | Latest observation remains above the 20 s investigation goal; unpaired single runs do not establish a trend. |
| No resident service in local mode | The local CLI performs direct SQLite operations and does not require a separately running TAPRepo service. No long-lived daemon is part of the verified CLI workflow. | Architectural property; no dedicated process-tree test. |
| No mandatory GPU | The verified base install uses Django/SQLite and local lexical retrieval; no GPU package/device is required. | Met for the base path. |
| No mandatory network access after installation | The base wheel was installed and exercised locally without optional `requests`; explicit network-disabled execution was not run. | Base path is designed for offline use; network isolation remains unverified. |

## Import and search results

The post-optimization import implementation avoids repeated FTS index setup during a JSONL document batch. A 10-document Django regression test enforces a maximum of 75 SQL statements while retaining the existing per-import bounds and atomic behavior. The assertion is a ceiling, not a claim that every run issues exactly 75 statements.

On 10,000 documents, full CLI search p50/p95 was 588/614 ms post-opt versus 528/556 ms in the initial run. This wall-clock metric includes Python/Django startup, and it was slower post-opt in this comparison. Do not infer a database-search regression from it. The direct service-only sample is the more relevant lexical query metric, but its inline measurement procedure has not yet been added as a standalone checked-in benchmark runner.

## Earlier source repeat (2026-12-09)

An earlier 10,000-document, 30-search run is recorded in `benchmarks/results/2026-12-09-linux-10000-docs-current.json`. It verified 10,000 imported documents and `PRAGMA integrity_check=ok`. CLI help p50/p95 was 93.6/106.4 ms; JSONL import took 32.232 s; CLI search p50/p95 was 655/760 ms; child `ru_maxrss` was 69,648 KiB; final SQLite size was 8,110,080 bytes. This is a predecessor measurement, not the latest source result. The single-run variance means the difference from the latest run is not evidence of a code regression or improvement.

## Final post-hardening current-source run (2026-12-09)

`benchmarks/results/2026-12-09-linux-10000-docs-final.json` records a fresh 10,000-document import and 30 CLI searches after the output-parent ownership fix and benchmark connection-cleanup fix. It verified all 10,000 documents and `PRAGMA integrity_check=ok`; stderr was empty with `ResourceWarning` promoted to an error. CLI help p50/p95 was 103.2/172.4 ms; JSONL import took 28.044 s; CLI search p50/p95 was 563/862 ms; child `ru_maxrss` was 69,568 KiB (67.9 MiB); and the final SQLite file was 8,110,080 bytes. This single unpaired run is above the 20 s import goal, above the 64 MiB RSS target, and missed the 150 ms help p95 target. CLI search includes process startup and is not the service-only search measure. Run-to-run variance remains a limitation.

## Unsupported or outstanding measurements

- 100k documents imported as multiple valid <=10,000-record transactions.
- Enforced 512 MiB/1 CPU, 1 GiB/1 CPU, 2 GiB/2 CPU, or 4 GiB/2 CPU runs.
- Cold versus warm startup split, process-tree RSS sampling, CPU time, and dependency-footprint comparison.
- Exact structured-query service latency and broader lexical workloads/query distributions.
- Windows, macOS, ARM, and constrained-container behavior.
- Semantic, hybrid, embedding, and generative latency/quality; these capabilities are not verified implementations.

Do not convert a synthetic result into a production guarantee. Keep target status tied to the raw JSON artifacts and exact test/benchmark commands.
