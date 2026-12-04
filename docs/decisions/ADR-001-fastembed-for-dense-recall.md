# ADR-001: Use FastEmbed for dense recall

## Status

Accepted

## Date

2026-11-24

## Context

Second Brain's Markdown claims and frontmatter remain the canonical memory store.
The previous dense encoder created 256-dimensional token and character-hash features;
those vectors did not represent semantic similarity. Retrieval also depends on the
existing workspace, status, maturity, and provenance rules.

## Decision

Use FastEmbed `0.9.1` with `BAAI/bge-small-en-v1.5` (384 dimensions) to generate real
embeddings. Keep SQLite storage, FTS5, RRF, graph expansion, and the existing metadata
gates. Keep dense scanning in-process until measured corpus size or latency justifies a
vector index. FastEmbed is optional: if its runtime is unavailable, hybrid recall
returns lexical results.

Each vector hash includes the FastEmbed version, model, dimension, and normalization
format. `sync_vectors` therefore rebuilds vectors after a model-format change, and
dense search excludes old signatures during migration.

## Alternatives considered

- **Mem0:** provides agent-memory extraction and storage, which would duplicate the
  manually curated Markdown and trust policy. Its current OSS release also no longer
  includes graph memory.
- **txtai:** offers a broader all-in-one retrieval layer, but adds a larger dependency
  surface while still needing an adapter for Second Brain's workspace and trust gates.
- **sqlite-vec:** could replace the in-process vector scan, but it is pre-v1. Revisit
  only if measured search cost warrants that dependency.

## Consequences

- First use downloads and caches the quantized ONNX model; the model and library are
  pinned in code and `requirements-rag.txt`.
- Existing hashed vectors are rebuilt through the existing daemon/sweep sync path.
- Markdown remains authoritative, and no new vector database or RAG daemon is added.
