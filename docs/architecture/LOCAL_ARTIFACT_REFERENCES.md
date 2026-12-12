# Local-only artifact references

TAPRepo can list large files without storing or transmitting their contents.
Use this for Burp projects and other evidence that should stay on a researcher's
workstation.

## Record contract

Create a record at `POST /api/v1/artifacts/` with `storage_mode: "local"` and
the following metadata:

```json
{
  "storage_mode": "local",
  "title": "dadafzar.com/burp/session.burp",
  "kind": "evidence",
  "sensitivity": "restricted",
  "local_root": "pentest",
  "local_path": "dadafzar.com/burp/session.burp",
  "machine_label": "main-laptop",
  "original_filename": "session.burp",
  "size_bytes": 123456789,
  "sha256": "<64 lowercase hex characters>",
  "content_type": "application/octet-stream",
  "engagement": 42
}
```

`local_path` is relative to the configured root ID, never an absolute host path.
TAPRepo stores only metadata for local references. The artifact download route
returns `409 Conflict` with the local location metadata; it never serves local
file bytes. Reposting the same workspace/root/path updates the reference, so
sync is idempotent.

Private file uploads are limited to 20 MiB per file. The local sync client
uploads eligible files at or below that limit and registers larger files as
local references. The upload is idempotent for unchanged files: a matching
title, size, and SHA-256 is skipped on later runs. If a file changes, the new
content is uploaded as a new artifact record. Large file bytes never leave the
local machine.

## Local sync client

The client uses Python's standard library. Never put a token in a command
argument or a checked-in file. Use an account that can write to the workspace.
The client accepts a short-lived access token or account credentials. In an
interactive terminal, it prompts for the username and hides the password when
no valid cached token is available. The rotating-token cache has owner-only
file permissions; the password is not saved there.

- `TAPREPO_BASE_URL`
- optionally `TAPREPO_ACCESS_TOKEN`, or `TAPREPO_USERNAME` and `TAPREPO_PASSWORD`
- optionally `TAPREPO_WORKSPACE_ID`; it is discovered when the account has one workspace
- optionally `TAPREPO_ENGAGEMENT_IDS` as JSON mapping directory names to engagement IDs; otherwise the client matches an existing engagement by its agent `project_key` or a unique exact title match
- optionally `TAPREPO_TARGET_IDS` as JSON mapping directory names to target IDs; otherwise the client matches a folder name against an existing Target's address or name

For an interactive laptop session, only set the server URL. The client prompts
for credentials when needed:

```bash
export TAPREPO_BASE_URL=https://taprepo.pythonanywhere.com
```

Folders under the pentest root are treated as target directories. Create their
Target records first, using the folder slug as the Target `name`; the sync client
then attaches artifacts and Knowledge documents to that target. An existing
engagement is matched only by its stable agent `project_key` or a unique exact
title match; the client never creates an engagement during file sync. If the
target/engagement relation is missing, sync creates it as `pending_review` and
never approves scope. Set `TAPREPO_ENGAGEMENT_IDS` to override or disambiguate
the match. Preview the transfer first. Dry-run
does not require API credentials and prints only file names, sizes, and whether
each file will be uploaded or remain local:

```bash
python integrations/agent-tools/taprepo_local_artifacts.py sync \
  --root /home/work/pentest --dry-run
python integrations/agent-tools/taprepo_local_artifacts.py sync \
  --root /home/work/pentest
```

The client skips virtual environments, caches, symlinks, and common credential
files. Files up to 20 MiB are marked `restricted` and uploaded to private
storage; files above 20 MiB are hashed locally and only their hash, size, and
relative path are sent. Target files attach to the Target matching their folder
name or address. Files that look like root-level archives are matched to their
corresponding target folder.

Existing private uploads keep their original association by default. After the
server has the artifact association endpoint, backfill Target and matched
Engagement associations without uploading the file again by running the
reconciliation command:

```bash
python integrations/agent-tools/taprepo_local_artifacts.py reconcile \
  --root /home/work/pentest
```

`reconcile` also updates existing Knowledge records by their stable source
labels, including records that already have a Target or Engagement attached.
It creates missing Engagement-to-Target links as `pending_review`; it never
approves scope. If an Engagement title does not exactly match its target folder,
provide `TAPREPO_ENGAGEMENT_IDS` as a JSON map from folder name to Engagement ID
before running the command. Do not map unrelated engagements just to fill the
association.

Markdown import creates Knowledge documents. It does not create structured
Finding records. Use the agent `finding-upsert` command only after a human has
approved the matching Engagement-to-Target link as `in_scope`; this prevents
unreviewed or stale report text from becoming an active Finding.

For agent-driven updates, `sync` and `sync-knowledge` accept `--path` relative
to the configured root. The path can select a single file or a directory and
cannot traverse symbolic links or leave the root. This lets an agent attach one
new report without re-scanning the full workspace:

```bash
python integrations/agent-tools/taprepo_local_artifacts.py sync \
  --root /home/work/pentest --path 'acme-portal/reports/final.md'
python integrations/agent-tools/taprepo_local_artifacts.py sync-knowledge \
  --root /home/work/pentest --path 'acme-portal/reports/final.md'
```

Sync the selected scope notes, state files, findings, and Markdown reports into
the Knowledge index. Common credential assignments and private-key blocks are
redacted before sending. Each Knowledge document is limited to 256 KiB. Review
the dry-run list first; it does not require API credentials:

```bash
python integrations/agent-tools/taprepo_local_artifacts.py sync-knowledge \
  --root /home/work/pentest --dry-run
python integrations/agent-tools/taprepo_local_artifacts.py sync-knowledge \
  --root /home/work/pentest
```

## Local agent resolution

The agent maps the `local_root` ID to a trusted local directory. For example,
`{"pentest": "/home/work/pentest"}` maps the `pentest` root. The helper
`resolve_local_artifact()` verifies the relative path remains inside that root,
checks that the file exists and has the recorded size, and can optionally verify
the full SHA-256. It returns a local path, not file contents. The agent should
use a local tool such as Burp or a bounded parser to inspect large binary
captures; sending a multi-gigabyte capture directly to an LLM is not useful.

Cloud agents can see the record but cannot read the laptop's file. They need a
separately authenticated local connector running on the laptop to retrieve or
analyze its contents.
