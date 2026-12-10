# Retrieval evaluation status

Status: lexical correctness and latency smoke tests exist; a versioned retrieval-quality dataset and quality-score runner are not yet implemented.

## Verified behavior today

- `Knowledge` service tests cover workspace-scoped citations, current-revision citations, deletion/update behavior, FTS rebuild, bounded fallback, title normalization for Persian/Arabic variants, title-only excerpts, and excerpt offsets.
- A synthetic 10,000-document FTS5 corpus returned five results for each of 30 `SharedTokenBluewhale` service queries. The direct service p50/p95 was 26.8/29.3 ms, with four SQL statements per sample. This is a latency smoke test, not a relevance evaluation: all notes intentionally contain the same query term.
- API/CLI tests exercise cross-workspace isolation. These are security regressions, not retrieval-quality scores.
- No generated answers or semantic/vector/hybrid retrieval are claimed.

## Missing evaluation evidence

There is no checked-in, versioned ground-truth dataset measuring Recall@K, MRR, nDCG@K, citation validity over a judged corpus, groundedness, or insufficient-evidence behavior. No comparison of lexical, semantic, or hybrid retrieval has been run. No quantized-model comparison or model/license/resource evaluation exists because a real embedding provider and model artifact have not been selected or provisioned.

## Next evaluation dataset requirements

The first dataset version should use only synthetic, non-sensitive documents and include:

- English, Persian, and cross-language queries/documents.
- Exact identifiers and lexical matches.
- Semantic paraphrases and hard negatives.
- Duplicate, revised, and deleted document cases.
- Insufficient-evidence questions.
- Untrusted instructions embedded in source text.
- Cross-workspace records that must never appear in another workspace's results.

Each query should carry a stable ID, workspace, query text, expected document/revision IDs, graded relevance labels, and a case category. Evaluation must build the same fresh synthetic corpus for each retrieval mode, report Recall@K/MRR/nDCG@K plus citation validity and latency, and verify SQLite integrity and workspace boundaries. Do not mix timing-only smoke results with relevance or groundedness scores.

## Reproduction and limits

The current performance smoke artifact is `benchmarks/results/2026-12-08-linux-10000-service-search-postopt.json`; its JSON note discloses that the one-off service measurement used an inline runner, not a checked-in standalone script. The CLI latency artifacts and environment caveats are in `BASELINE.md` and `PERFORMANCE.md`.

Until a judged dataset and evaluator are added, retrieval quality is unscored. Semantic, hybrid, extractive-answer quality, generative groundedness, and cross-language relevance remain unverified.
