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

Private file uploads use a separate mode and are limited to 20 MiB. Keep large
files local and index only reviewed text in Knowledge.

## Local sync client

The client uses only the Python standard library. Set these values in the
private environment of the laptop agent; never put the access token in a
command argument or a checked-in file:

- `TAPREPO_BASE_URL`
- `TAPREPO_ACCESS_TOKEN`
- `TAPREPO_WORKSPACE_ID`
- `TAPREPO_ENGAGEMENT_IDS` as JSON mapping project directory names to engagement IDs
- optionally `TAPREPO_TARGET_IDS` as JSON mapping project directory names to target IDs

Preview local-only references for files larger than 20 MiB, then sync their
metadata:

```bash
python integrations/agent-tools/taprepo_local_artifacts.py sync \
  --root /home/work/pentest --dry-run
python integrations/agent-tools/taprepo_local_artifacts.py sync \
  --root /home/work/pentest
```

The client skips virtual environments, caches, symlinks, and known credential
files. It hashes large files locally; it sends only the hash and metadata.

Sync the selected scope notes, state files, findings, and Markdown reports into
the Knowledge index. Common credential assignments and private-key blocks are
redacted before sending. Review the dry-run file list first:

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
