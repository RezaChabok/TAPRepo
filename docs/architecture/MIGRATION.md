# Migration, backup, restore, and recovery

Status: current source tree supports clean initialization and explicit Django migrations. An end-to-end upgrade of the original user database has intentionally not been performed. Run these procedures only on data you own or are explicitly authorized to administer.

## Safety rules

1. Never point development migrations or tests at the original or only copy of a database.
2. Stop application writers before taking an offline file copy. For a live SQLite database, do not copy only the main `.sqlite3` file while WAL mode may be active; use SQLite's backup API.
3. Keep the backup outside the repository, restrict permissions, and verify it before any migration.
4. Do not initialize a legacy database with `taprepo init`. It deliberately refuses any existing unrecognized, legacy, or incomplete database.
5. The built-in `taprepo backup` accepts the current complete TAPRepo schema and the specifically recognized prior TAPRepo schema. It creates a SQLite backup and `.manifest.json`; when evidence files exist, it also creates a `.artifacts.zip` sidecar. It refuses overwrite and uses a consistent SQLite backup operation.
6. Current migration code quarantines records with ambiguous or absent workspace ownership. It does not create memberships or infer user ownership. Review and reconcile quarantined records explicitly before normal use.

## Prepare a protected copy of a legacy database

Choose new paths with sufficient disk space; the destination must not already exist. Stop API/server processes first, or use the SQLite online backup API while the source is live. Example for the latter:

```bash
export TAPREPO_SOURCE_DB="$HOME/data/legacy.sqlite3"
export TAPREPO_BACKUP_DB="$HOME/private-backups/legacy-before-v2.sqlite3"
python -c 'import os,sqlite3; s=sqlite3.connect("file:"+os.environ["TAPREPO_SOURCE_DB"]+"?mode=ro", uri=True); d=sqlite3.connect(os.environ["TAPREPO_BACKUP_DB"]); s.backup(d); d.close(); s.close()'
chmod 600 "$TAPREPO_BACKUP_DB"
python -c 'import os,sqlite3; c=sqlite3.connect("file:"+os.environ["TAPREPO_BACKUP_DB"]+"?mode=ro", uri=True); print(c.execute("PRAGMA integrity_check").fetchone()[0]); c.close()'
```

Expected integrity result: `ok`. Keep the backup and record its size and checksum in a private operational log. Do not put database contents or secrets in Git or benchmark artifacts.

## Dry-run and migrate only a disposable copy

Make another working copy from the verified backup. Set `TAPREPO_DB_PATH` to that copy before invoking Django; `API/API/settings.py` honors this variable. `migrate --plan` lists pending operations but does not apply them. Review the plan before applying:

```bash
export TAPREPO_DB_PATH="$HOME/scratch/legacy-v2-review.sqlite3"
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
cd API
python manage.py showmigrations
python manage.py migrate --plan
python manage.py migrate --noinput
python manage.py check
python manage.py migrate --check
```

`migrate --check` is supported by current Django. A clean disposable install can instead be created with `taprepo init`; use a new, absent path.

## Inventory, protected backup, and reconciliation

`taprepo-reconcile` is a migration-safety utility; it never runs Django migrations or promotes a database, and it opens input databases with SQLite read-only/query-only connections. In WAL mode SQLite may update ephemeral `-shm` lock/read-mark bookkeeping; the main database and WAL data remain unchanged. If policy forbids even shared-memory bookkeeping changes, use a closed, private snapshot rather than a live WAL database. The inventory report contains table/column names, counts, migration labels, SQLite integrity, and foreign-key results—not record values. Backup/report outputs are created as new mode-`0600` files and existing destinations are refused.

Start with an authorized private copy, not the original/only database. For a live SQLite source, the utility uses SQLite's online backup API; do not copy only the main database file while WAL may be active. Keep all backup and report outputs outside the repository, and create a private destination directory first:

```bash
export TAPREPO_LEGACY_DB="$HOME/private-staging/legacy.sqlite3"
export TAPREPO_PRIVATE_DIR="$HOME/private-backups"
install -d -m 700 "$TAPREPO_PRIVATE_DIR"
python taprepo_reconcile.py inventory "$TAPREPO_LEGACY_DB" \
  --output "$TAPREPO_PRIVATE_DIR/legacy-inventory.json"
python taprepo_reconcile.py backup "$TAPREPO_LEGACY_DB" \
  --output "$TAPREPO_PRIVATE_DIR/legacy-before-v2.sqlite3"
```

After reviewing the inventory and obtaining explicit authorization, create a separate working copy from the verified backup at a new path. Apply Django migrations only to that isolated copy. Preserve the original and verified backup unchanged. Then compare the pre-migration backup with the migrated copy:

```bash
python taprepo_reconcile.py compare \
  --before "$TAPREPO_PRIVATE_DIR/legacy-before-v2.sqlite3" \
  --after "$HOME/scratch/legacy-v2-review.sqlite3" \
  --output "$TAPREPO_PRIVATE_DIR/legacy-reconciliation.json"
```

The JSON report classifies results as `success`, `failure`, or `uncertain`. For recognized TAPRepo schemas it checks SQLite integrity and foreign keys, selected preserved entity fields, relationship multiplicities, workspace ownership mappings, quarantine counts/membership isolation, and two explicit transformations: Parameter Site splitting by workspace and vulnerability-occurrence splitting by owner. Signatures are compared in a private temporary SQLite store to keep memory bounded; raw record content and signature digests are not written into the report. Source migration-history availability is reported but does not replace schema/data checks.

`success` means the supported checks matched; it is not approval to promote the copy. `failure` means a tested integrity, relationship, ownership, or count invariant failed. `uncertain` means the schema or mapping could not be safely classified. For `failure` or `uncertain`, stop and investigate the isolated copy; do not infer missing ownership/relationships or promote it. The automated suite uses synthetic SQLite fixtures only. No real legacy database, including the original database, has been migrated or reconciled by this utility. The tool does not currently claim coverage for arbitrary or future legacy schemas.

## Promote only after review

Keep the original database and verified backup unchanged. Configure the application to use the accepted migrated copy by setting `TAPREPO_DB_PATH` in a private environment or configuration file. Do not overwrite or rename the original as part of this procedure. Run `python manage.py check`, API authentication/scope tests, and `taprepo doctor --json` against the selected database. Quarantined rows remain hidden from ordinary workspace selection until an administrator explicitly reviews and reassigns them.

## JSONL transfer

Portable export/import schema version 1 handles targets, parameters, and current document revisions. It is workspace-scoped; quarantined workspaces cannot be selected. Export refuses a workspace with engagements, scope links, evidence files, or engagement-scoped findings/documents because v1 cannot preserve those relationships. Use the complete backup command for that data until a newer portable bundle format exists. Import streams one JSONL record at a time, validates each row before applying it, and wraps writes in one transaction so a late invalid row rolls back the batch. Current bounds: 16 MiB per file, 10,000 records, 512 KiB per line, and the Knowledge document size limit per document. Symlink inputs are rejected. Dry-run validates format and content without writing; it does not reserve uniqueness keys or guarantee future absence of database conflicts.

```bash
taprepo export --workspace WORKSPACE_ID --format jsonl --output records.jsonl
taprepo import records.jsonl --workspace WORKSPACE_ID --dry-run --json
taprepo import records.jsonl --workspace WORKSPACE_ID --on-conflict error --json
```

`--on-conflict` applies to document identity/content conflicts (`error`, `skip`, or `replace`); target and parameter records are merged using their workspace-scoped identity. Exports are created as new mode-`0600` files and never overwrite an existing path. JSONL carries assessment content; store and transfer it with the same confidentiality as the source database.

## Database backup and restore

Use new output paths. The backup command refuses overwrites and verifies schema and integrity before and after copying. The sidecar manifest records format, timestamp, SQLite version, integrity result, and migration versions. When evidence artifacts exist, the companion `.artifacts.zip` contains only private storage files whose hashes and sizes match the database. Keep the SQLite file, manifest, and artifact archive together. Restore verifies archive members against database metadata, rejects unsafe paths and mismatched hashes, and restores files under `TAPREPO_ARTIFACT_ROOT` (default: `~/.local/share/taprepo/artifacts`). SQLite is still not encrypted by TAPRepo.

```bash
taprepo backup --output "$HOME/private-backups/taprepo.sqlite3"
taprepo restore --input "$HOME/private-backups/taprepo.sqlite3" --dry-run --json
taprepo restore --input "$HOME/private-backups/taprepo.sqlite3" \
  --output "$HOME/scratch/taprepo-restored.sqlite3" --json
taprepo doctor --json
```

Restore writes only to a new database path and will not replace the input or an existing destination. Validate the restored database with `taprepo doctor`, `PRAGMA integrity_check`, scoped record counts, and representative searches before changing the application configuration. Keep the database, manifest, and any `.artifacts.zip` sidecar together; use the same artifact root configuration in the restored application.

## Recovery

- Failed migration: do not retry against the only copy. Preserve the failed disposable copy for diagnosis; create a fresh working copy from the verified backup and correct the procedure there.
- Invalid or incomplete backup: do not restore it over any database. Verify the backup source and repeat the backup to a new path.
- Unexpected data loss, ownership, or relation changes: stop promotion, preserve evidence and logs, and compare the disposable copy with the untouched original/backup. Do not synthesize missing relationships.
- Rollback: point the application to the untouched original or restore the verified backup to a new location. Changes written after the backup will not exist in that restored copy.
- Delete temporary database copies only after the maintainer approves their disposal; consider WAL/SHM sidecars and filesystem snapshots when handling sensitive material.
