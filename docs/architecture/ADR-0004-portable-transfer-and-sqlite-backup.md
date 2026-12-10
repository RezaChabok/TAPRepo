# ADR-0004: Versioned JSONL transfer and verified SQLite backup/restore

Date: 2026-12-08
Status: Accepted

## Context

Assessment records and knowledge documents need a portable transfer format and data recovery path. Input may be malformed or hostile; exports can contain sensitive evidence and must not silently overwrite files. SQLite live-file copying is unsafe when writes or WAL are active.

## Decision

Use schema-version-1 JSONL for workspace-scoped target, parameter, and current document revision records. Stream rows, enforce file/line/record/document bounds, reject symlink inputs, validate before each write, and run imports in one transaction. Dry-run performs validation without writes. Exports create new private files and refuse overwrites. Use SQLite's online backup API for v2 database backup and restore, verify schema and `PRAGMA integrity_check`, write a private manifest, and require restore to a new path.

## Alternatives considered

- CSV for nested records and revisions: rejected as a primary interchange format because relations and nested findings are awkward to represent.
- Loading unbounded JSON into memory or mutating rows as the file is parsed without a transaction: rejected due resource and partial-write risk.
- Copy the main SQLite file directly: rejected for live/WAL consistency risks.
- Overwrite restore destinations: rejected because an accidental path error could destroy the only usable database.

## Consequences

- Current import bounds are 16 MiB, 10,000 rows, 512 KiB per line, and the Knowledge per-document byte limit.
- The interchange format is versioned; unsupported versions are rejected rather than guessed.
- Portable exports contain sensitive assessment content; protect them like database backups.
- `taprepo backup` verifies complete v2 schemas only. Legacy conversion requires a protected disposable copy, the explicit Django migration procedure, and `taprepo-reconcile` for schemas it recognizes; reconciliation does not authorize promotion.
- The manifest records format and migration metadata but does not encrypt data. SQLite confidentiality at rest remains an OS/disk responsibility.

## Evidence

CLI integration tests cover private export permissions, dry-run, target/parameter/document JSONL roundtrip, invalid-batch atomicity, backup manifest creation, restore to a new path, and search against restored knowledge. Synthetic reconciliation tests cover read-only inventory, protected no-overwrite backup/report creation, accepted explicit splits/quarantine, record and relationship loss, before/after FK violations, and uncertain schema classification. The original database was not migrated.
