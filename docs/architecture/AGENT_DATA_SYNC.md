# Agent Data Sync

## Purpose

Hermes and other local agents can register target inventory, submit validated findings for authorized engagements, make concise Knowledge searchable, and retrieve target- or engagement-scoped records through TAPRepo's existing REST API. The client in `integrations/agent-tools/taprepo_agent.py` uses Python's standard library and the existing JWT cache helper, so the agent path adds no runtime package dependencies.

## Data flow

```mermaid
flowchart LR
    Agent[Hermes or local agent] --> Client[taprepo_agent.py]
    Client -->|target key + address| Target[Target inventory]
    Client -->|authorized assessment key| Engagement[Planned engagement]
    Engagement -->|target link| Review[Human scope review]
    Review -->|in_scope approval| Finding[Structured finding]
    Client -->|sanitized summary + stable label| Knowledge[Knowledge document and FTS index]
    Agent -->|query + engagement/target filters| Search[Knowledge search API]
    Search --> Agent
    Files[Local reports and evidence] -->|selected path only| ArtifactClient[taprepo_local_artifacts.py]
    ArtifactClient -->|up to 20 MiB| Private[Private artifact storage]
    ArtifactClient -->|over 20 MiB| LocalRef[Local-only reference]
```

## Commands

Set `TAPREPO_BASE_URL` in the Hermes execution environment. Set
`TAPREPO_WORKSPACE_ID` only when the account can access multiple workspaces.
Authentication uses a supplied access token or the existing owner-only rotating
JWT cache. Assign a dedicated editor account in the intended workspace.

For a local checkout, expose the client commands and install the skill with
symlinks (rerun after moving the checkout):

```bash
ln -s "$PWD/integrations/agent-tools/taprepo_agent.py" "$HOME/.local/bin/taprepo-agent"
ln -s "$PWD/integrations/agent-tools/taprepo_local_artifacts.py" "$HOME/.local/bin/taprepo-sync"
ln -s "$PWD/integrations/hermes/skills/taprepo-agent" "$HOME/.hermes/skills/taprepo-agent"
```

The Hermes skill uses those client paths by default. A fresh Hermes session is
needed before the new skill is loaded.

- `targets-upsert --file <json>` creates or updates one or more Target records by canonical address. Set `name` equal to the top-level pentest directory key when that directory represents the target; artifact and Knowledge sync then match the folder to the Target by address or name. It does not create an engagement or approve scope.
- `project-upsert --file <json>` creates a planned engagement or finds an existing engagement by `state.taprepo_agent.project_key`. Use it for an actual authorized assessment, not for each target folder. Targets linked to that engagement start as `pending_review`; only an authorized human can approve scope.
- `engagements-list` prints the accessible evaluation IDs, titles, stable project keys, and statuses so an operator can map target folders explicitly when names do not match.
- `finding-upsert --file <json>` refuses to write unless the target is linked as `in_scope`. It records the structured finding and one scoped Knowledge document. Use `engagement_id` in the input when selecting an existing evaluation whose title or stable `project_key` differs from the target folder. The document `source_label` is `agent-finding:<project_key>:<target-hash>:<source_ref>`. The client finds the linked finding on retries and updates it instead of creating another. When recovering from an interrupted first write, it reuses one exact engagement/target/name/attack-vector match and stops if that match is ambiguous.
- `search --query ... --target-address ...` searches target-scoped Knowledge without requiring an engagement. Add an engagement filter for an active assessment.
- `taprepo_local_artifacts.py sync --root <root> --path <relative-path>` uploads a selected file up to 20 MiB or registers larger files as local-only references. `sync-knowledge` can index one selected Markdown file.
- `taprepo_local_artifacts.py reconcile --root <root>` repairs Target associations on already-synced artifacts and Knowledge documents by matching their source paths. Existing Knowledge is found across all scope filters by its stable `local-pentest:` source label. Existing artifact bytes are never uploaded again. Missing Engagement-to-Target links remain `pending_review`; set an explicit `TAPREPO_ENGAGEMENT_IDS` mapping if folder names do not uniquely identify the intended assessment.

The local agent client serializes write commands with an owner-only lock in `~/.cache/taprepo/agent-writes.lock`. This prevents two local Hermes workers from racing through the create/link steps. Stable target addresses, project keys, and Knowledge labels make ordinary retries idempotent. Separate hosts do not share that lock; if several independent hosts will write the same source references concurrently, add database-enforced idempotency keys before enabling that deployment pattern.

## Agent and methodology boundary

Validated findings become available in Knowledge search as soon as the document service indexes them. Threat intelligence remains available through the existing VIH agent-context endpoint. A new finding or threat feed may suggest a methodology change, but maintained methodology is not edited automatically: the agent submits a cited VIH methodology proposal and an authorized human reviews it. Accepted material still requires review before it is merged into a maintained skill.

## Rate limits and recovery

The clients do not retry a `429` in a tight loop. They report the `Retry-After` header when the API supplies it. Stop writing requests for that workspace until the interval expires, then rerun the same stable target key or finding source reference. The client updates already-created objects and skips already-synced artifacts; do not generate a new key just to retry.

The Markdown importer writes Knowledge documents only. It does not infer structured Findings from report prose. `finding-upsert` requires a human-approved `in_scope` Engagement-to-Target link and a stable `source_ref` before it writes a Finding.

## Data handling

Knowledge content must be concise and sanitized. Do not send raw credentials, cookies, personal data, unredacted requests, or large PoCs to Knowledge. The local artifact client can keep files over 20 MiB on the laptop, while storing only their hash, size, and relative local path on TAPRepo. Select individual files in agent workflows; a whole-root sync is an explicit operator action.
