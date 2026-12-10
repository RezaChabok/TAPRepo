# Verified baseline and current measurements

Recorded: 2026-12-08
Baseline source commit: `7d3e1eded2b56a149eb372251fd95012e5444016` (`main`)
Implementation branch: `refactor/v2-core-architecture`

## Source-verified starting point

The baseline is a Django/DRF application with `Target` and `Parameter` apps, SQLite persistence, JWT endpoints, and two remote HTTP CLI scripts (`targets` and `parameters`). It did not contain a direct local CLI, workspace authorization model, or Knowledge app. The original source and database were not migrated in place.

The first startup check exposed the reported `Parameter.models.Site` import mismatch. This was corrected while retaining the legacy `ParameterSite` name as an alias. The baseline application route inventory, confirmed from `API/API/urls.py`, `API/Target/urls.py`, and `API/Parameter/urls.py`, is:

- `/admin/`
- `/api/token/` and `/api/token/refresh/`
- DRF router routes under `/targets/`, including list/create, detail CRUD, `GET /targets/all_subdomains/`, and `PUT /targets/update_target/`.
- DRF router routes under `/parameters/`, including list/create and detail CRUD.

Contract details retained and covered by tests include target filtering by `address`; parameter filters `site`, `type`, and `top`; single and `params`-batch parameter creation; the legacy batch response `{"done":"done"}`; authenticated API access; and JWT obtain throttling. `Parameter` list responses remain name lists. The legacy wrappers still use HTTP and require explicitly configured `TAPREPO_USER` and `TAPREPO_PASS`; no default credentials are provided. `TAPREPO_URL` defaults to loopback HTTP. The `targets` wrapper's `get_target_ips()` was corrected to use the existing address-filtered list route rather than a nonexistent `target_details` route.

## Data and safety notes

- The original SQLite database remains local and excluded from Git. A separately protected backup was created outside the repository with mode `0600`; its exact path and data are intentionally omitted. The working database was not used for migrations or tests.
- The original database remains locally present and is removed from the Git index. Development migrations and CLI integration tests use in-memory, temporary, or scratch databases only.
- Legacy records without safe ownership are assigned to a quarantined workspace named `Legacy records — review required`; normal workspace selection excludes it.
- New local CLI storage defaults to `$XDG_DATA_HOME/taprepo/taprepo.sqlite3`, or `~/.local/share/taprepo/taprepo.sqlite3`, and can be overridden with `TAPREPO_DB_PATH`.
- HTTP/API access uses JWT and workspace membership. A member can read; editor/admin can write. Select a workspace with `X-TAPRepo-Workspace` or the `workspace` query parameter when an API user has multiple memberships.
- SQLite is not encrypted at rest by TAPRepo. Protect the data directory and backups with OS permissions and disk encryption.

## Verified runtime

Environments used on 2026-12-08:

- Initial-v2 benchmark and original stabilization checks: Linux `7.3.7-300.fc45.x86_64`, glibc 2.44.
- Post-optimization benchmarks, service-search sample, final test suite, and wheel smoke: Linux `7.3.8-300.fc45.x86_64`, glibc 2.44.
- CPython 3.14.9
- Django 6.0.7
- Django REST Framework 3.17.2
- SQLite 3.53.1; FTS5 capability probe succeeds
- Four CPUs reported by the host; no 512 MiB/1-core resource cap was applied

The declared package lower bound follows the installed Django package metadata (`Requires-Python >=3.12`). Linux x86_64 is the only platform measured here; Windows, macOS, ARM, and constrained-container behavior remain unverified.

## Synthetic performance measurements

The original application had no runnable pre-change performance baseline. The first 1k/10k measurements below are therefore a baseline for the initial TAPRepo v2 implementation, not a comparison with the original application. A second run used the same benchmark harness and workloads after JSONL/FTS import optimizations. The runs used the same Python, SQLite, and reported CPU count, but the Linux kernel changed from 7.3.7 to 7.3.8; treat cross-run deltas as indicative rather than a tightly controlled experiment.

Raw CLI benchmark results:

- Initial v2: [`benchmarks/results/2026-12-08-linux-1000-docs.json`](../../benchmarks/results/2026-12-08-linux-1000-docs.json), [`benchmarks/results/2026-12-08-linux-10000-docs.json`](../../benchmarks/results/2026-12-08-linux-10000-docs.json)
- Post-optimization: [`benchmarks/results/2026-12-08-linux-1000-docs-postopt.json`](../../benchmarks/results/2026-12-08-linux-1000-docs-postopt.json), [`benchmarks/results/2026-12-08-linux-10000-docs-postopt.json`](../../benchmarks/results/2026-12-08-linux-10000-docs-postopt.json)
- Direct lexical-service sample: [`benchmarks/results/2026-12-08-linux-10000-service-search-postopt.json`](../../benchmarks/results/2026-12-08-linux-10000-service-search-postopt.json)
- Current-source 10k repeat (2026-12-09): [`benchmarks/results/2026-12-09-linux-10000-docs-current.json`](../../benchmarks/results/2026-12-09-linux-10000-docs-current.json)

Reproduction for the CLI runs (each command uses a fresh private scratch database and writes a new, no-overwrite result JSON):

```bash
RUN_TAG="$(date -u +%Y%m%dT%H%M%SZ)"
SCRATCH_RUN="$HOME/.hermes/cache/scratch/taprepo-benchmark-$RUN_TAG"
mkdir -p "$SCRATCH_RUN"
python benchmarks/bench_taprepo.py --documents 1000 --repetitions 30 --scratch-dir "$SCRATCH_RUN/dbs-1k" --output "$SCRATCH_RUN/1000-docs.json"
python benchmarks/bench_taprepo.py --documents 10000 --repetitions 30 --scratch-dir "$SCRATCH_RUN/dbs-10k" --output "$SCRATCH_RUN/10000-docs.json"
```

The harness runs 30 full CLI searches and verifies imported row counts plus SQLite integrity. Search timings include Python/Django startup; the direct-service measurement excludes process startup and was run against 10,000 synthetic documents with one warmup and 30 measured samples. That one-off service measurement used an inline runner rather than a checked-in standalone script, as disclosed in its JSON note.

| Measurement | 1k initial | 1k post-opt | 10k initial | 10k post-opt |
|---|---:|---:|---:|---:|
| CLI help p50 / p95 | 90.6 / 115.3 ms | 99.1 / 108.6 ms | 89.0 / 102.9 ms | 98.6 / 109.5 ms |
| Fresh DB init | 9.675 s | 9.382 s | 9.270 s | 9.727 s |
| JSONL note import | 3.007 s | 2.379 s (-20.9%) | 46.500 s | 27.071 s (-41.8%) |
| Lexical CLI search p50 / p95 | 556 / 695 ms | 567 / 636 ms | 528 / 556 ms | 588 / 614 ms |
| Max child RSS (`ru_maxrss`) | 69,956 KiB | 70,208 KiB | 69,836 KiB | 69,692 KiB |
| Final SQLite file | 1,323,008 B | 1,331,200 B | 8,101,888 B | 8,110,080 B |

The import measurements improved in these runs; CLI search p50 was slower post-opt at both sizes, while p95 improved at 1k and was slower at 10k. Kernel change and run-to-run variance mean this does not establish a search regression or improvement. Help p95 remained below the 150 ms target. Peak child RSS was about 68.1–68.6 MiB, above the 64 MiB goal. A separate valid-workspace target-list process sample was 579.6 ms, below the 1 s database-command-startup goal, but it is a single observation rather than a percentile.

The direct `search_documents` service measurement on 10k synthetic documents returned five results per sample, four SQL statements per call, and p50/p95 of 26.8/29.3 ms. This is below the 200 ms lexical-service p95 goal for this workload. Exact structured-query service latency was not measured. `ru_maxrss` is a child-process lifetime maximum, not sampled process-tree RSS. No 512 MiB/1-core or other constrained-resource run, 100k multi-batch import, cold-page-cache experiment, generation, or semantic retrieval benchmark has been completed. The JSONL per-import safety limit remains 10,000 records; 100k remains a future multi-batch benchmark rather than a supported single import.

## Verified checks to date

- Fresh `manage.py check --verbosity 2`: no issues.
- Fresh `manage.py makemigrations --check --dry-run --verbosity 2`: no changes detected.
- Fresh Django test suite: 38 tests passed in 22.541 s on an in-memory SQLite test database.
- Fresh strict-warning standard-library suite: 26 tests passed in 173.658 s with `PYTHONWARNINGS=error::ResourceWarning`.
- These final checks used an isolated scratch DB path and ephemeral test-only `SECRET_KEY`; the original `API/db.sqlite3` and protected backup were not test targets.
- Latest-source wheel `taprepo_local-2.0.0.dev0-py3-none-any.whl`: 74,491 bytes, SHA256 `6fbec3e3dd41d6e4359efa69c2368a005c586228ad2edcc3dbcc295524eccea8`; built with the declared PEP 517 configuration and installed in a fresh virtual environment with `requests` absent.
- Installed `taprepo` and `taprepo-reconcile` help passed outside the checkout without creating a database. The installed CLI passed synthetic target/parameter/document creation, lexical citation search, three-record JSONL export/import to a second DB, backup and restore to a separate DB. Restored counts were one target, parameter, document and revision; SQLite integrity was `ok`; export/backup/restored DB modes were `0600`.
- Installed `taprepo-reconcile inventory` returned `success`, `integrity=ok`, zero FK violations, and a mode-`0600` JSON report.
- A regression test reproduces and verifies the legacy `get_target_ips()` route correction.

Final verification and remaining gates are tracked in `IMPLEMENTATION_STATUS.md`, `PERFORMANCE.md`, and `EVALUATION.md`.
