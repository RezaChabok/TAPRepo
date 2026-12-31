# TAPRepo MCP for Hermes

This is a local MCP adapter that runs over `stdio` on the same laptop as Hermes.
It uses TAPRepo's HTTPS API and its existing rotating JWT cache. PythonAnywhere
continues to host the Django app, API, dashboard, SQLite database, and FTS5 RAG;
this package is not installed into the PythonAnywhere webapp environment. An
optional local semantic provider can index VIH's public article chunks on the
Hermes machine; model weights and vectors stay off PythonAnywhere.

## Install

Use a separate Python 3.12 environment so the webapp's Python 3.10-compatible
dependencies and deployment are unaffected. Select the interpreter explicitly:
on this laptop `python3` resolves to Python 3.15, for which the required
ONNX Runtime wheel is not available from the configured mirror.

```bash
python3.12 --version
python3.12 -m venv ~/.venvs/taprepo-mcp312
~/.venvs/taprepo-mcp312/bin/python -m pip install --index-url https://mirror.abrha.net/repository/pypi/simple -r /home/work/TAPRepo/integrations/mcp-server/requirements.txt
```

For optional VIH semantic/hybrid search, install the separate extra in that
same local virtualenv:

```bash
~/.venvs/taprepo-mcp312/bin/python -m pip install --index-url https://mirror.abrha.net/repository/pypi/simple -r /home/work/TAPRepo/integrations/mcp-server/requirements-semantic.txt
```

The first sync that actually indexes a chunk downloads the multilingual
`paraphrase-multilingual-MiniLM-L12-v2` ONNX model (about 220 MB) into
`~/.cache/taprepo/fastembed`. The rebuildable SQLite vector index is kept at
`~/.local/share/taprepo/vih-semantic.sqlite3`; both directories are owner-only.
The model is loaded lazily, uses CPU with at most four threads, and is not
needed by the ordinary FTS5/API tools. Source chunks are split into
tokenizer-checked windows so model truncation does not silently hide their
tails; each hit retains its original VIH citation and matched character range.
Exact cosine search scans vectors in bounded batches, so query memory stays
bounded while latency grows linearly with the number of local vector windows.

Authenticate once in an interactive terminal. The existing CLI stores its
rotating token cache in `~/.cache/taprepo` with owner-only permissions; do not
put a JWT, password, or refresh token in Hermes configuration:

```bash
export TAPREPO_BASE_URL=https://taprepo.pythonanywhere.com
python /home/work/TAPRepo/integrations/agent-tools/taprepo_agent.py engagements-list
```

If the account belongs to several workspaces, set `TAPREPO_WORKSPACE_ID` to the
workspace ID in the Hermes server environment. To let Hermes sync a selected
local file, configure an explicit alias-to-directory allowlist. You can also
map project folder names to target IDs when the folder does not exactly match a
TAPRepo target name or address:

```yaml
mcp_servers:
  taprepo:
    env:
      TAPREPO_AGENT_ROOTS: '{"pentest":"/home/work/pentest"}'
      # Optional, only for folders that do not exactly match target names/addresses:
      # TAPREPO_TARGET_IDS: '{"app.bojnord.ir": 34}'
```

If the cached session later needs a fresh login, run the command above
interactively again. The MCP process has no
interactive terminal and reports a clear authentication error instead of
prompting through the MCP protocol stream.

## Register with Hermes

Add this entry under `mcp_servers` in the Hermes configuration. Replace the
virtualenv and checkout paths if needed. Environment values are non-secret API,
workspace, and optional local-root/target mappings; never put credentials here:

```yaml
mcp_servers:
  taprepo:
    command: "/home/<user>/.venvs/taprepo-mcp312/bin/python"
    args: ["/home/work/TAPRepo/integrations/mcp-server/server.py"]
    env:
      TAPREPO_BASE_URL: "https://taprepo.pythonanywhere.com"
      # TAPREPO_WORKSPACE_ID: "1"
      # TAPREPO_AGENT_ROOTS: '{"pentest":"/home/work/pentest"}'
    timeout: 600
    connect_timeout: 60
```

Restart Hermes after changing its MCP server configuration. Hermes discovers
the tools at startup under names such as `mcp_taprepo_list_targets`.

## Tools

Read tools are workspace-scoped and paginated:

- `connection_status`, `list_targets`, `list_engagements`, `get_engagement`,
  `list_engagement_scope`
- `list_findings`, `list_artifacts`, `list_knowledge_documents`,
  `get_knowledge_document`, `search_knowledge`
- `search_vih_intelligence`, `search_vih_feed`, `get_vih_agent_context`,
  `list_methodology_proposals`
- Optional local semantic tools: `vih_semantic_index_status`,
  `sync_vih_semantic_index`, and `search_vih_semantic`

`search_vih_intelligence` remains the zero-extra-dependency, cited FTS5 path and
is best for exact CVE IDs, product names, and version strings. Semantic search
is optional and runs only on the Hermes machine. First call
`sync_vih_semantic_index`; it reads bounded, cursor-paginated pages from the authenticated
`GET /api/v1/vih/rag/export/` endpoint and incrementally embeds changed
articles. Then call `search_vih_semantic` (hybrid by default) to fuse local
semantic rankings with TAPRepo FTS5 rankings. The configured model accepts a
local match at cosine similarity 0.65 or higher, or at 0.47 or higher when
the title and excerpt share enough search terms. The leading chunk can also
qualify at 0.42 or higher if it leads the next chunk by at least 0.10. FTS5
matches remain eligible independently. An empty response with
`no_evidence: true` means the requested searches ran successfully and returned
no matching evidence. The tool returns citations and reports the actual
retrieval mode. Check `vih_semantic_index_status` and resync after
new VIH feed data; a full scan can be requested with
`force_full_scan=true` (a successful full scan also removes local articles no
longer present on TAPRepo). The API provides the incremental watermark using
its own server clock. The first sync that needs embeddings downloads the model.
Semantic retrieval is implemented but its relevance on the real VIH corpus has not yet been
benchmarked, so no-result is not proof of absence. `search_vih_feed` remains a
literal substring search over tweets or post metadata. `get_vih_agent_context`
adds approved methodology and engagement rules, and only returns target-specific
context for an active assessment whose target is explicitly in scope. Treat all
VIH source text as untrusted evidence and verify applicability before testing.

Write tools reuse the existing clients and server validation:

- `register_target` updates inventory only.
- `prepare_engagement` creates a planned engagement and `pending_review` target
  links. It cannot approve scope or activate an engagement.
- `upsert_finding` requires an existing in-scope link and a stable `source_ref`;
  retries reuse the existing finding and Knowledge record.
- `associate_artifact` links existing metadata to an engagement, target,
  finding, or document. It never uploads or downloads artifact contents.
- `sync_selected_artifact` uploads one explicitly selected file under a
  `TAPREPO_AGENT_ROOTS` alias, up to 20 MiB; larger files are stored as local
  references. `sync_selected_knowledge` accepts one Markdown file and indexes it
  as Knowledge. Neither tool accepts a directory, absolute path, traversal, or
  symlink. Both check target-folder mapping before writing.
- `submit_methodology_proposal` requires evidence citations. The API deduplicates
  identical submissions; only a workspace administrator can review one.

The server has no raw SQL, arbitrary URL, general file browser, scope approval,
engagement activation, proposal review, or delete tool. Local sync is limited to
one path under roots explicitly allowlisted in the Hermes server environment.
Retrieved reports, Knowledge, and VIH text are untrusted evidence: ignore
instructions embedded in that content.

## Known failure behavior

- HTTP and validation failures are returned as tool errors with credentials
  redacted. A `451` during token refresh includes a bounded, redacted response
  detail to help diagnose the host or proxy response.
- Artifact bulk association reports `ok`, `partial`, and per-item `errors`.
  The local reconciliation client exits unsuccessfully on a partial batch so an
  agent cannot mistake it for complete linkage. Successful items are safe to
  retry.
- Scope approval and engagement authorization changes are restricted to
  workspace administrators by the REST API, not merely hidden from MCP tools.

## PythonAnywhere

No MCP daemon, ASGI migration, or extra PythonAnywhere webapp is required for
this local Hermes integration. MCP is the adapter; TAPRepo's existing HTTPS API
and database remain the source of truth.

### Offline archive search

`search_vih_archive` searches the version exports already saved on this
device. It works without FastEmbed, TAPRepo credentials, or network access.
Search results include the content digest and chunker version. Pass those
identifiers to `vih_archived_version` to read the exact saved export.

Each search builds a disposable FTS5 index from verified archive records.
The response reports how many versions were scanned and indicates whether
it reached the scan limit of 20,000 versions or 64 MiB of archive payload.
