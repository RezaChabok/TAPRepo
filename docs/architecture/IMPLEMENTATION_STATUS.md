# TAPRepo v2 implementation status

Last updated: 2026-12-10
Baseline commit: `7d3e1eded2b56a149eb372251fd95012e5444016`
Working branch: `refactor/v2-core-architecture`
Working tree: implementation changes are uncommitted. No push, publish, or commit was performed.

## Milestones

| Milestone | Status | Evidence / limits |
|---|---|---|
| M0 — Baseline | Partial, baseline documented | Original-app performance was not measurable because the original application did not start. Synthetic initial-v2 and post-optimization measurements are recorded in `BASELINE.md`; environment drift and unsupported targets are explicit. |
| M1 — Core integrity | Implemented for the existing API; engagement additions not regression-tested in this change | Shared Target/Parameter services, workspace authorization/isolation, reusable asset registry, explicit engagement scope links, and in-scope finding validation. Prior suite results below predate this change. |
| M2 — Data evolution and local CLI | Current migrations implemented for fresh installs; scratch migration applied; original DB untouched | Engagement and artifact migrations, private artifact storage, paired database/artifact backup code, and updated schema recognition. A production database upgrade remains deliberately unperformed. |
| M3 — Knowledge and lexical retrieval | Revisioned knowledge API and context filters implemented; current changes not regression-tested | Documents can link to engagements/targets/findings, and retrieval defaults to general workspace notes unless the caller supplies context. JSONL v1 refuses extended engagement data. No PDF parsing, chunk-level citations, persisted jobs, or 100k-record benchmark. |
| M4 — Optional semantic/hybrid | Deferred; unavailable, not scaffolded as a working feature | `onnxruntime`, `sqlite-vec`, and `llama-cpp-python` are absent. `semantic`/`hybrid` requests clearly fall back to lexical with `semantic_provider_disabled`. No model weights were downloaded and no real semantic/vector integration was claimed. |
| M5 — Optional generation | Deferred; unavailable | No generator provider or local model was installed/exercised. There is no `ask` command or generated-answer claim. |
| M6 — Interfaces and release | Partial | Added versioned REST APIs, OpenAPI schema route, JWT agent access, and a session-based server-rendered dashboard with internal module pages and browser forms. Current package build/release has not been rerun. No PDF extra, CI release workflow, or published package. |
| M7 — Future enhancements | Not started | No MCP, remote model provider, PostgreSQL, OCR, graph retrieval, or advanced reranking. |

## Current architecture expansion — 2026-12-10

- Added `Engagement` under `Workspace`, explicit `EngagementTarget` scope decisions, methodology/version/phase/state fields, and append-only `EngagementEvent` records.
- Added versioned APIs for workspaces, engagements, events, scope links, findings, private artifacts, and revisioned knowledge documents/search. The legacy `/targets/`, `/parameters/`, and token paths remain.
- Added authorization gates: an engagement cannot be activated without an authorization reference, rules of engagement, and at least one linked target marked `in_scope`; the findings API enforces the same scope link.
- Added a server-rendered dashboard with workspace selection, internal module lists and details, and browser forms. The API remains available separately for agents.
- Artifacts are stored outside the repository with random names and private modes. SQLite backup code now emits a paired `.artifacts.zip` and manifest; restore checks saved hashes and sizes. These backup changes have not been integration-tested in this update.
- Ran `manage.py check` and `makemigrations --check --dry-run` successfully. Applied all migrations to `/tmp/taprepo-architecture-migrate.sqlite3` only. No test suite was added or run; the original `API/db.sqlite3` was not opened or migrated.

## Implemented areas

- Preserved the existing `/targets/`, `/parameters/`, JWT token, admin, and legacy HTTP wrapper paths/shapes. Added regression coverage for API authentication, throttling, batch creation, update semantics, validation, viewer write denial, and workspace isolation.
- Added workspace membership roles and workspace-scoped records. Legacy unowned/ambiguous records are quarantined instead of exposed or assigned to an arbitrary user. Parameter sites and Target sites are workspace-scoped; serializers, API queries, CLI reads, and exports filter cross-workspace relations.
- Added local direct CLI commands for workspace, target, parameter, document, lexical search, index status/rebuild, JSONL import/export, backup, restore, doctor, and initialization. `--help` is side-effect-free. Existing remote wrappers still need explicit credentials and a running authenticated API.
- Added document revisions, current-revision citations, safe local text/Markdown ingestion, deletion/update semantics, FTS5 capability probing, rebuild, Persian character normalization, and bounded text-search fallback.
- Added schema-version-1 JSONL for targets, parameters, and current document revisions. Import is bounded (16 MiB, 10,000 rows, 512 KiB per line) and transactional. Export refuses overwrite and creates mode-`0600` files on the tested POSIX platform.
- Added SQLite backup/restore that refuses overwrite, verifies supported v2 schema and integrity, and writes a private metadata manifest. SQLite contents are not encrypted by TAPRepo.
- Added baseline, migration/recovery, and four ADR documents; updated English and Persian READMEs. Added a synthetic benchmark harness and raw 1k/10k result JSON.

## Commands actually run

Fresh post-change verification on 2026-12-08, using the isolated review virtual environment and a randomly generated ephemeral `SECRET_KEY`. `TAPREPO_DB_PATH` pointed to `/home/work/.hermes/cache/scratch/taprepo-final-verify.iRPCNB/app.sqlite3`; the Django test runner used its in-memory SQLite test database. No migration or test used the original database.

```text
cd API && python manage.py check --verbosity 2
  System check identified no issues (0 silenced).

cd API && python manage.py makemigrations --check --dry-run --verbosity 2
  No changes detected.

cd API && python manage.py test --verbosity 2
  Ran 38 tests in 22.541s; OK. The test database was in-memory SQLite.

PYTHONWARNINGS=error::ResourceWarning python -m unittest discover -s tests -v
  Ran 26 tests in 173.658s; OK, no ResourceWarning promoted to an error.

git diff --check && git diff --cached --check
  Both working-tree and index whitespace checks passed after the documentation and result artifacts were updated.
```

## Latest verification — 2026-12-09

- `manage.py check --verbosity 2`: no issues; `makemigrations --check --dry-run --verbosity 2`: no changes detected. The full Django suite passed 46 tests in 27.754 s; the runner used an in-memory SQLite test database, with `TAPREPO_DB_PATH` directed to scratch and an ephemeral test-only `SECRET_KEY`.
- `PYTHONWARNINGS=error::ResourceWarning python -m unittest discover -s tests -v`: 53 tests passed in 260.599 s.
- Regression tests reproduce and cover bounded JSONL export (record, file-byte, and line limits before serialization), export-temp cleanup, bounded manifest reads/type validation, backup-temp cleanup, local input path races, and sticky shared-output rejection when the directory owner is untrusted. A small benchmark-harness test also confirms its verification connection closes without a `ResourceWarning`.
- The independent review's sticky-directory concern was valid: `secure_output_path` now accepts shared sticky directories only when owned by root or the effective user. The synthetic attacker-owner test failed before the fix and passed afterward. The reported backup temp leak was already fixed in the current tree and its failure-injection regression passes.
- Targeted Ruff checks passed on the safety/transfer modules and tests; `taprepo_cli.py` passed the `E4,E7,E9,F` subset. `ruff format --check` passed on the nine selected modules/tests, and `git diff --check` plus `git diff --cached --check` passed. This is not a full-repository Ruff gate. The `mypy` launcher remains unavailable because its entrypoint imports a missing `mypy` module.
- Latest 10k synthetic benchmark: `benchmarks/results/2026-12-09-linux-10000-docs-final.json`; it verified all 10,000 imports and SQLite integrity. See `PERFORMANCE.md` for measured latency, import time, and RSS limits.
- Fresh wheel: `taprepo_local-2.0.0.dev0-py3-none-any.whl`, 81,794 bytes, SHA256 `7e7aa8fa9a0db4dd8dc52a8e4b1e4fc124f4c3afa99ec9982cc67fbe6b9d8e80`. The archive contains `taprepo_filesystem.py`. Built with `uv build --force-pep517 --no-build-isolation --python /usr/bin/python3`; isolated offline build dependency resolution remains unavailable because cached `setuptools>=69` is missing and the package index previously timed out.
- Installed-wheel smoke used a fresh Python 3.14.9 virtual environment with `uv pip install --no-deps`; Django/DRF came from the existing review overlay, where optional `requests` was absent. The installed CLI lifecycle passed help, init/doctor, workspace/target/parameter/document, three-record JSONL export/import, citation search, backup/restore, and reconciliation. The imported module resolved from the venv's `site-packages`, and the installed path guard rejected a synthetic attacker-owned sticky directory.
- Lifecycle readback verified one target, parameter, document, and revision; restored SQLite integrity was `ok`, inventory classification was `success`, invalid manifest shape was rejected, and DB/JSONL/manifest/restore/report outputs were mode `0600`. A clean dependency installation from an online package index remains unverified.
- No current-source test, benchmark, or wheel operation used the original `API/db.sqlite3` or the protected backup. Test and benchmark databases were synthetic or scratch-only.

Earlier packaging/install smoke (previous source snapshot; retained for history):

- Rebuilt `taprepo_local-2.0.0.dev0-py3-none-any.whl` from the then-current source tree with PEP 517 build isolation (74,491 bytes; SHA256 `6fbec3e3dd41d6e4359efa69c2368a005c586228ad2edcc3dbcc295524eccea8`).
- Installed the wheel into a fresh virtual environment. Django/DRF/JWT dependencies resolved; optional `requests` was absent. Installed `taprepo --help` and `taprepo-reconcile --help` passed outside the checkout and created no database.
- Installed-wheel lifecycle smoke initialized a private database, created target/parameter/document records, searched and verified the citation, exported three records, imported all three into a second database, and retrieved the imported citation.
- The installed CLI created a verified backup and restored it to a separate scratch database. Readback found one target, one parameter, one document, and one document revision; restored DB integrity was `ok`, and export/backup/restored DB files were mode `0600`.
- Installed `taprepo-reconcile inventory` returned classification `success`, integrity `ok`, and zero FK violations; its JSON report was mode `0600`. Reconciliation tests use synthetic databases only.
- The direct executable and both legacy wrapper `--help` paths passed in the source checkout without database creation or server credentials.

Synthetic performance runs and verified service-level search are documented in `BASELINE.md` and `PERFORMANCE.md`; all benchmark outputs are synthetic and are not production guarantees.

## Data-safety boundary

The original `API/db.sqlite3` was not migrated or used by tests. Work ran against an in-memory Django test database, temporary CLI databases, or scratch copies. Its recorded protected backup remains outside the repository. The original file is locally present; its Git-index deletion is staged to avoid committing the database. Do not treat `taprepo init` as a legacy upgrade tool: it refuses existing unrecognized/legacy databases. Follow `MIGRATION.md` on a verified disposable copy first.

## Remaining work / risks

1. Reconciliation supports only recognized TAPRepo schema families and declared transformations. Synthetic fixtures cover representative shared findings/sites, splits, quarantine, relationships, and integrity failures; arbitrary/future production schemas remain uncertain and require human review.
2. Do not migrate/promote the original database until a maintainer reviews a disposable-copy migration and its reconciliation report. No real legacy copy was migrated in this work.
3. Current retrieval is lexical. Semantic/vector retrieval and model generation remain unavailable because no compatible local provider plus model artifact has been installed and evaluated; requests for unavailable modes must continue to degrade explicitly.
4. 100k records via multiple valid bounded imports, exact structured-query service latency, constrained-memory/CPU runs, and process-tree RSS sampling remain unverified. One 10k FTS service-search sample measured 30 calls, four SQL statements per call, and 29.3 ms p95; this is synthetic and not a service-wide guarantee. The SQL-budget regression also caps 10-document JSONL imports at 75 statements. Latest 10k import measured 28.044 s, still above the 20 s investigation goal; earlier repeats were 27.071 s and 32.232 s, and these unpaired single runs do not establish a trend. The latest CLI help p95 and child RSS also exceed their targets. See `PERFORMANCE.md`.
5. The installed base CLI and reconciliation entry point were verified without optional `requests`; legacy HTTP wrapper help was tested from the source checkout, not as installed standalone scripts.
6. The current dashboard is server-rendered and does not run methodology steps or agent jobs. No PDF parser, persisted job queue, encrypted database, or scheduled backup policy is provided. Artifact backup/restore still needs a dedicated integration verification before being relied on operationally.
7. Type checking remains incomplete: the `mypy` launcher currently fails because its installed entrypoint imports a missing `mypy` module; no production/static type-check release gate is configured.
8. SQLite input hardening pins paths with `O_NOFOLLOW` where available and opens through `/proc/self/fd`; it fails closed when descriptor paths are unavailable. This implementation is verified on Linux only; Windows, macOS, and other non-procfs platforms remain unverified.

Next recommended work: implement deterministic revision-aware chunking and a versioned lexical retrieval evaluation dataset, with chunk citations and workspace/revision isolation tests. Before interpreting any benchmark as a release guarantee, add a checked-in service-only runner, test 100k records as multiple <=10,000-record atomic imports, and run enforced resource caps where supported. Keep semantic/vector and generative integrations disabled until real artifacts, licensing, resource limits, compatibility, and retrieval quality can be verified.
