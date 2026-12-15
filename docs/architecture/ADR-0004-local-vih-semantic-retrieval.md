# ADR-0004: Keep optional VIH semantic retrieval on the Hermes machine

Date: 2026-12-15
Status: Implemented in source; deployment and relevance evaluation pending

## Context

VIH's central FTS5 index is small and cheap to host, but exact-term matching can
miss Persian/English paraphrases and related vulnerability concepts. The free
PythonAnywhere deployment has a tight CPU, disk, and worker budget, so a model
runtime and vector database do not belong in that web application. Hermes runs
on the user's laptop and can carry an optional model and a rebuildable local
index.

## Decision

- Keep VIH article text, chunks, canonical citations, and exact FTS5 search in
  TAPRepo. Add an authenticated, read-only `GET /api/v1/vih/rag/export/` route
  with a maximum page size of two and an article-ID cursor. Incremental export
  accepts a timezone-aware `updated_since` watermark and returns a server-clock
  `exported_at` timestamp for the next incremental sync.
- Add an optional local FastEmbed provider to the TAPRepo MCP process. Use
  `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (384-dimensional
  vectors), downloaded only when the operator first synchronizes semantic
  search. The standard MCP/API install remains usable without this dependency.
- Store the rebuildable vectors and chunk provenance in a private local SQLite
  database. Split each source chunk into tokenizer-checked windows of at most
  112 tokens with a small word overlap; each result still cites the original
  VIH chunk and reports the matched character range. Use exact cosine scoring
  in 512-vector NumPy batches, avoiding a separate vector server and keeping
  query memory bounded. CPU inference uses at most four threads.
- Expose explicit status, sync, and search tools. Semantic search is hybrid by
  default: merge local semantic and central FTS5 ranks with reciprocal-rank
  fusion, preserve source citations, and report which retrieval paths worked.
- A regular incremental sync re-reads a ten-minute overlap and upserts changed
  articles. A successful full scan uses the stable article cursor, reconciles
  articles, and removes local rows no longer present in the central corpus.
  Interrupted scans do not advance the watermark or prune rows.
- Keep the general workspace Knowledge search lexical. Do not put model files,
  vectors, or FastEmbed in PythonAnywhere or in the base package requirements.

## Alternatives considered

- Run inference or a vector database on PythonAnywhere Free: rejected because
  it competes with the web app for its limited disk/CPU and adds a large native
  dependency to deployment.
- Use only FTS5: retained as the required exact identifier path, but it does
  not address paraphrase and cross-language retrieval.
- Add a hosted embedding API: rejected for now because it adds recurring cost,
  sends VIH query text to a third party, and is not needed for this corpus.
- Add a vector database/HNSW index locally: rejected initially because exact
  batched cosine is simpler and avoids another service/dependency. Its query
  latency grows linearly with the indexed chunk count, so benchmark before the
  corpus grows substantially.

## Consequences and limits

- The first sync that indexes a chunk requires network access to download the
  model and retrieve pages. Model files are about 0.22 GB in the FastEmbed
  model catalog; each 384-dimensional float32 vector uses about 1.5 KiB before
  SQLite and metadata overhead. A long source chunk can create several windows.
- Search remains available through FTS5 without installing the optional model.
  Semantic search requires a completed local sync and an installed compatible
  FastEmbed runtime. `force_full_scan=true` checks all current articles and
  prunes removed central articles; it does not re-embed unchanged chunks unless
  the model fingerprint changed.
- The provider returns retrieval candidates, not generated answers. Retrieved
  source text remains untrusted and must be checked for date, affected version,
  source quality, and target authorization.
- A real bilingual, human-labeled VIH query set has not been evaluated. Do not
  treat implementation or model catalog support as evidence of retrieval
  quality. Compare Recall@k, MRR/nDCG, citation accuracy, cold/warm latency,
  memory, and local index size before relying on semantic results as the only
  retrieval path.
- The new API route is source code only until deployed to PythonAnywhere. The
  local MCP tools also require the optional extra and a fresh Hermes process.

## References

- [FastEmbed supported models](https://qdrant.github.io/fastembed/examples/Supported_Models/)
- [PythonAnywhere Free account limits](https://help.pythonanywhere.com/pages/FreeAccountsFeatures/)
