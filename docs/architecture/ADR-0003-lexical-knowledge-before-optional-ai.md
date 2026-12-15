# ADR-0003: Ship revisioned lexical knowledge; defer semantic and generative providers

Date: 2026-12-08
Status: Accepted

## Context

The base system must work offline on CPU without model packages, downloads, a vector server, or external services. Search results must remain scoped, revision-aware, and cite stored sources. Optional embedding and generation integrations require real platform/model evaluation and must not be represented by placeholder interfaces as completed features.

## Decision

Implement workspace-scoped Documents and immutable revisions, bounded plain-text/Markdown ingestion, a lazily created rebuildable SQLite FTS5 index, a bounded per-workspace text fallback, and source-linked lexical citations. No embedding, vector, or generative provider is enabled or bundled. Requests for `semantic` or `hybrid` search are explicitly reported as lexical fallback (`semantic_provider_disabled`); no automatic model download or network fallback occurs.

## Alternatives considered

- Make AI dependencies or model weights part of the base installation: rejected because it harms offline install size/startup and weakens optionality.
- Add mock provider adapters and advertise semantic/answer functionality: rejected because scaffolding is not a verified integration.
- Return an unmarked lexical result for a semantic request: rejected because it would misrepresent the mode used.

## Consequences

- P0 structured and lexical retrieval remains usable without optional packages.
- FTS5 is probed at runtime; fallback refuses workspaces exceeding the configured bounded document/byte caps.
- Citations identify the current document revision; the system does not claim that a citation proves generated entailment because no generator exists.
- M4/M5 semantic and generation acceptance gates remain deferred until a real local provider, quality set, resource limits, and integration tests are available.

## Evidence

Knowledge tests cover size/query bounds, workspace-scoped citations, revision replacement, deletion, FTS rebuild, Persian character normalization, and bounded fallback. Local CLI tests exercise document lifecycle, search, import/export, and restored-database search. Optional AI libraries and models were not installed or exercised in this milestone.

## Scope clarification — 2026-12-15

This decision applies to general workspace Knowledge retrieval. The separate
VIH threat-intelligence adapter now has an optional local semantic/hybrid
provider described in [ADR-0004](ADR-0004-local-vih-semantic-retrieval.md). It
does not add an embedding dependency or model to TAPRepo's base package or
PythonAnywhere deployment.
