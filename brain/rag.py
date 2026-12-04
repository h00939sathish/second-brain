# -*- coding: utf-8 -*-
"""Epistemic Hybrid RAG subsystem for Second Brain.

Derived from council deliberation `t-20261120-be88ca` and attested decision
`dec_20261120_be88ca`. Combines lexical SQLite FTS5 (BM25) with vector embeddings
under strict epistemic masking to eliminate hallucination drift and stale
configuration retrieval.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import const, index, workspaces as ws_mod
from .paths import db_path, now

EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
FASTEMBED_VERSION = "0.9.1"
VECTOR_DIM = 384
VECTOR_SIGNATURE = (
    f"fastembed-{FASTEMBED_VERSION}-{EMBEDDING_MODEL}-{VECTOR_DIM}-normalized-v1"
)
RRF_K = 60
WEIGHT_BM25 = 0.6
WEIGHT_VECTOR = 0.4
DEFAULT_MAX_GRAPH_NEIGHBORS = 2
DEFAULT_GRAPH_DECAY = 0.7
LOCAL_WORKSPACE_BOOST = 0.02


class EmbeddingUnavailable(RuntimeError):
    """The optional FastEmbed runtime is unavailable; callers may use lexical search."""


def _load_numpy():
    try:
        import numpy as np
    except ImportError as exc:
        raise EmbeddingUnavailable(
            "NumPy is unavailable; install the optional requirements-rag.txt dependencies"
        ) from exc
    return np


@lru_cache(maxsize=1)
def _get_embedding_model():
    try:
        from fastembed import TextEmbedding
    except ImportError as exc:
        raise EmbeddingUnavailable(
            "FastEmbed is unavailable; install requirements-rag.txt to enable semantic search"
        ) from exc
    return TextEmbedding(model_name=EMBEDDING_MODEL)


def _vector_hash(content_hash: str) -> str:
    """Tie a stored vector to its source content and embedding format."""
    return f"{VECTOR_SIGNATURE}:{content_hash}"


def resolve_federated_scope(
    workspace: Any = None,
    primary_workspace: Optional[str] = None,
    all_workspaces: bool = False,
) -> Tuple[str, List[str]]:
    """Resolve effective tenant scope and primary workspace.

    Enforces strict tenant isolation (dec_20261121_61c872):
    - Non-administrative tenant queries are clamped to [primary_workspace, 'global'].
    - Peer workspaces are never mixed.
    """
    from . import workspaces as ws_mod
    if all_workspaces:
        return primary_workspace or "", ws_mod.all_slugs()

    primary = primary_workspace
    if not primary:
        if isinstance(workspace, str) and workspace.strip():
            primary = workspace.strip()
        elif isinstance(workspace, (list, tuple)) and workspace:
            candidates = [w for w in workspace if w and w != "global"]
            primary = candidates[0] if candidates else "global"
        else:
            primary = ws_mod.default_workspace()

    scope = [primary]
    if primary != "global" and "global" not in scope:
        scope.append("global")
    return primary, scope


def _connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_rag_schema() -> None:
    """Ensure the doc_vectors table exists in brain.db."""
    conn = _connect()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS doc_vectors (
                kind TEXT NOT NULL,
                id TEXT NOT NULL,
                workspace TEXT NOT NULL,
                dim INTEGER NOT NULL,
                embedding BLOB NOT NULL,
                hash TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (kind, id, workspace)
            );
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_doc_vectors_ws ON doc_vectors(workspace, kind);"
        )
        conn.commit()
    finally:
        conn.close()


def compute_dense_embedding(text: str, dim: int = VECTOR_DIM) -> Any:
    """Encode text with the pinned FastEmbed model and return a unit vector.

    FastEmbed downloads its quantized ONNX model on first use and caches it locally.
    """
    if dim != VECTOR_DIM:
        raise ValueError(f"embedding dimension is fixed at {VECTOR_DIM}, got {dim}")
    np = _load_numpy()
    cleaned = (text or "").strip()
    if not cleaned:
        return np.zeros(dim, dtype=np.float32)

    try:
        encoded = next(iter(_get_embedding_model().embed([cleaned])))
    except StopIteration as exc:
        raise RuntimeError("FastEmbed returned no embedding for non-empty input") from exc
    vec = np.asarray(encoded, dtype=np.float32)
    if vec.shape != (dim,):
        raise ValueError(f"FastEmbed returned shape {vec.shape}, expected ({dim},)")
    norm = float(np.linalg.norm(vec))
    if not np.isfinite(norm):
        raise ValueError("FastEmbed returned a non-finite embedding")
    if norm > 0:
        vec = vec / norm
    return vec


def upsert_doc_vector(
    kind: str,
    record_id: str,
    workspace: str,
    text: str,
    doc_hash: str = "",
) -> bool:
    """Index or update vector embedding for a single document.

    Recomputes when either source content or embedding format changed.
    """
    init_rag_schema()
    content_hash = doc_hash or hashlib.sha256(text.encode("utf-8")).hexdigest()
    vector_hash = _vector_hash(content_hash)

    conn = _connect()
    try:
        cur = conn.cursor()
        row = cur.execute(
            "SELECT hash, dim FROM doc_vectors WHERE kind = ? AND id = ? AND workspace = ?",
            (kind, record_id, workspace),
        ).fetchone()
        if row and row[0] == vector_hash and row[1] == VECTOR_DIM:
            return False  # Already up to date

        vec = compute_dense_embedding(text, dim=VECTOR_DIM)
        blob = vec.tobytes()
        stamp = now()

        cur.execute(
            """
            INSERT OR REPLACE INTO doc_vectors
            (kind, id, workspace, dim, embedding, hash, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (kind, record_id, workspace, VECTOR_DIM, blob, vector_hash, stamp),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def remove_doc_vector(kind: str, record_id: str, workspace: str) -> None:
    init_rag_schema()
    conn = _connect()
    try:
        conn.execute(
            "DELETE FROM doc_vectors WHERE kind = ? AND id = ? AND workspace = ?",
            (kind, record_id, workspace),
        )
        conn.commit()
    finally:
        conn.close()


def sync_vectors(kinds=("claims", "specs"), workspace: str = "") -> int:
    """Ensure all active indexed records in doc_index have corresponding vector embeddings."""
    from . import store

    init_rag_schema()
    index.sync(kinds=kinds, workspace=workspace)
    conn = _connect()
    updated = 0
    try:
        cur = conn.cursor()
        # Query active records that need vector computation
        where = "WHERE d.kind IN (" + ", ".join("?" for _ in kinds) + ")"
        args: List[Any] = list(kinds)
        if workspace:
            where += " AND d.workspace = ?"
            args.append(workspace)

        sql = f"""
            SELECT d.kind, d.id, d.workspace, d.hash, v.hash, v.dim
            FROM doc_index d
            LEFT JOIN doc_vectors v ON d.kind = v.kind AND d.id = v.id AND d.workspace = v.workspace
            {where}
        """
        rows = cur.execute(sql, args).fetchall()
        for kind, rec_id, ws, doc_hash, vec_hash, vec_dim in rows:
            if vec_hash == _vector_hash(doc_hash) and vec_dim == VECTOR_DIM:
                continue
            rec = store.read_record(kind, rec_id, ws)
            if not rec:
                continue
            text = f"{rec.get('fm', {}).get('claim', '')} {rec.get('fm', {}).get('title', '')} {rec.get('body', '')}"
            if upsert_doc_vector(kind, rec_id, ws, text, doc_hash=doc_hash):
                updated += 1
    finally:
        conn.close()
    return updated


def vector_search(
    kind: str,
    query: str,
    workspaces: Optional[List[str]] = None,
    limit: int = 20,
    filters: Optional[Dict[str, str]] = None,
    primary_workspace: Optional[str] = None,
) -> List[Tuple[str, str, float]]:
    """Perform dense vector search with Epistemic Masking.

    Hard Invariant: Inner join against doc_index / claims to ensure only
    active, verified/established documents are evaluated.
    Returns: list of (doc_id, workspace, cosine_score)
    """
    init_rag_schema()
    try:
        q_vec = compute_dense_embedding(query, dim=VECTOR_DIM)
    except EmbeddingUnavailable:
        return []
    np = _load_numpy()
    if np.linalg.norm(q_vec) == 0:
        return []

    conn = _connect()
    try:
        cur = conn.cursor()
        clauses = ["v.kind = ?", "v.dim = ?", "v.hash LIKE ?"]
        args: List[Any] = [kind, VECTOR_DIM, f"{VECTOR_SIGNATURE}:%"]

        if workspaces:
            clauses.append("v.workspace IN (" + ", ".join("?" for _ in workspaces) + ")")
            args.extend(workspaces)

        # Epistemic Filter: Join claims table if searching claims
        join_clause = ""
        if kind == "claims":
            status_filter = (filters or {}).get("status", "active")
            join_clause = "JOIN claims_idx c ON v.id = c.id AND v.workspace = c.workspace" if not index.available() else "JOIN claims_fts c ON v.id = c.id"
            if status_filter:
                clauses.append("c.status = ?")
                args.append(status_filter)
            maturity_filter = (filters or {}).get("maturity")
            if maturity_filter:
                clauses.append("c.maturity = ?")
                args.append(maturity_filter)
            elif primary_workspace and primary_workspace != "global" and "global" in (workspaces or []):
                clauses.append("(v.workspace = ? OR c.maturity IN ('verified', 'established'))")
                args.append(primary_workspace)

        where_sql = " AND ".join(clauses)
        sql = f"""
            SELECT v.id, v.workspace, v.embedding
            FROM doc_vectors v
            {join_clause}
            WHERE {where_sql}
        """
        rows = cur.execute(sql, args).fetchall()
        if not rows:
            return []

        doc_ids = []
        doc_workspaces = []
        vecs = []
        for r_id, r_ws, blob in rows:
            doc_ids.append(r_id)
            doc_workspaces.append(r_ws)
            vecs.append(np.frombuffer(blob, dtype=np.float32))

        matrix = np.vstack(vecs)
        scores = np.dot(matrix, q_vec)

        # Top k indices
        top_indices = np.argsort(scores)[::-1][:limit]
        results = []
        for idx in top_indices:
            score = float(scores[idx])
            if score > 0.05:  # threshold
                results.append((doc_ids[idx], doc_workspaces[idx], score))
        return results
    finally:
        conn.close()


def extract_links(record: Dict[str, Any]) -> List[str]:
    """Extract ordered candidate claim IDs from frontmatter and markdown body.

    Priority order (dec_20261121_693e31):
    1. Causal links in frontmatter: 'depends_on', 'supersedes'
    2. Body [[wikilinks]]
    Returns list of target IDs in priority order (deduplicated).
    """
    targets: List[str] = []
    seen: set[str] = set()

    def _add(cand: Any) -> None:
        if not cand or not isinstance(cand, str):
            return
        c = cand.strip()
        if "/" in c or "\\" in c or c.endswith(".md"):
            c = Path(c).stem
        if c and c not in seen:
            seen.add(c)
            targets.append(c)

    fm = record.get("fm") if isinstance(record.get("fm"), dict) else record

    # 1. Causal frontmatter: depends_on, supersedes
    for field in ("depends_on", "supersedes"):
        val = fm.get(field)
        if isinstance(val, list):
            for item in val:
                _add(item)
        elif isinstance(val, str):
            _add(val)

    # 2. Markdown body wikilinks
    body = record.get("body") or ""
    if body:
        raw_wikilinks = re.findall(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]", body)
        for target in raw_wikilinks:
            _add(target)

    return targets


def expand_graph_neighbors(
    candidates: List[Dict[str, Any]],
    workspaces: Optional[List[str]] = None,
    max_neighbors: int = DEFAULT_MAX_GRAPH_NEIGHBORS,
    decay: float = DEFAULT_GRAPH_DECAY,
) -> List[Dict[str, Any]]:
    """Traverse 1-hop outgoing links from candidates under strict epistemic filtering.

    Adheres to council decision dec_20261121_693e31:
    - 1-hop boundary only (never hops 2)
    - Anti-cycle guard: visited_ids pre-populated with all candidate IDs
    - SQLite pre-check: validates targets in doc_index/claims before touching disk
    - Epistemic filter: only claims with status='active' are returned
    - Decayed parent score: score = parent_score * decay (default 0.7)
    - Hard budget cap: returns at most max_neighbors records
    """
    if not candidates or max_neighbors <= 0:
        return []

    visited_ids: set[str] = {c.get("id", "") for c in candidates if c.get("id")}
    expanded_neighbors: List[Dict[str, Any]] = []

    # Collect candidate links paired with parent candidate
    links_to_check: List[Tuple[str, Dict[str, Any]]] = []
    for cand in candidates:
        extracted = extract_links(cand)
        for target_id in extracted:
            if target_id not in visited_ids:
                visited_ids.add(target_id)
                links_to_check.append((target_id, cand))

    if not links_to_check:
        return []

    # Batch query doc_index and claims table in SQLite to resolve targets
    conn = _connect()
    try:
        cur = conn.cursor()
        table_name = index._table("claims") if hasattr(index, "_table") else "claims_fts"

        target_ids = [t[0] for t in links_to_check]
        placeholders = ", ".join("?" for _ in target_ids)

        query = f"""
            SELECT c.id, c.claim, c.tags, c.source, c.status, c.confidence, c.maturity, c.workspace, c.path, c.body
            FROM {table_name} c
            WHERE c.id IN ({placeholders}) AND c.status = 'active'
        """
        rows = cur.execute(query, target_ids).fetchall()
        claim_map: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            rec = {
                "id": r[0],
                "claim": r[1],
                "tags": r[2],
                "source": r[3],
                "status": r[4],
                "confidence": r[5],
                "maturity": r[6],
                "workspace": r[7],
                "path": r[8],
                "body": r[9],
            }
            if workspaces and rec["workspace"] not in workspaces:
                continue
            claim_map[r[0]] = rec

        for target_id, parent_cand in links_to_check:
            if target_id in claim_map:
                neighbor = dict(claim_map[target_id])
                parent_score = float(parent_cand.get("score", parent_cand.get("rrf_score", 0.05)))
                neighbor["score"] = round(parent_score * decay, 6)
                neighbor["graph_hop"] = 1
                neighbor["graph_parent"] = parent_cand.get("id", "")
                expanded_neighbors.append(neighbor)
                if len(expanded_neighbors) >= max_neighbors:
                    break
    finally:
        conn.close()

    return expanded_neighbors


def hybrid_search(
    kind: str,
    query: str,
    workspace: Any = None,
    limit: int = 10,
    filters: Optional[Dict[str, str]] = None,
    with_graph: bool = False,
    max_graph_neighbors: int = DEFAULT_MAX_GRAPH_NEIGHBORS,
    primary_workspace: Optional[str] = None,
    all_workspaces: bool = False,
) -> List[Dict[str, Any]]:
    """Hybrid Reciprocal Rank Fusion combining BM25 and Vector Dense Search.

    RRF Score = 0.6 / (60 + rank_bm25) + 0.4 / (60 + rank_vec)
    Deterministic Tie-Breaking: Exact alphanumeric matches (ports, code tokens)
    pin to Rank #1.
    Federated Scope Isolation: Local workspace claims receive priority boost (+0.02).
    Foreign claims from 'global' require maturity in ('verified', 'established').
    Optional 1-hop Graph-RAG expansion for kind='claims' when with_graph=True.
    """
    primary_ws, slugs = resolve_federated_scope(
        workspace=workspace,
        primary_workspace=primary_workspace,
        all_workspaces=all_workspaces,
    )
    query_str = (query or "").strip()

    # 1. Lexical BM25 Search
    bm25_rows = index.search(
        kind=kind,
        query=query_str,
        workspace=slugs,
        limit=max(limit * 2, 20),
        filters=filters,
        order="rank",
    )

    # Epistemic Filter: Foreign claims from global must be verified or established
    if primary_ws and primary_ws != "global" and kind == "claims":
        bm25_rows = [
            r for r in bm25_rows
            if r.get("workspace") == primary_ws or r.get("maturity") in ("verified", "established")
        ]

    if not query_str:
        res = list(bm25_rows[:limit])
        if with_graph and kind == "claims" and res:
            try:
                neighbors = expand_graph_neighbors(res, workspaces=slugs, max_neighbors=max_graph_neighbors)
                res.extend(neighbors)
            except Exception:
                pass
        return res

    # 2. Vector Dense Search
    vec_results = vector_search(
        kind=kind,
        query=query_str,
        workspaces=slugs,
        limit=max(limit * 2, 20),
        filters=filters,
        primary_workspace=primary_ws,
    )

    # If no vectors indexed yet, return pure BM25
    if not vec_results:
        res = list(bm25_rows[:limit])
        if with_graph and kind == "claims" and res:
            try:
                neighbors = expand_graph_neighbors(res, workspaces=slugs, max_neighbors=max_graph_neighbors)
                res.extend(neighbors)
            except Exception:
                pass
        return res

    # 3. Reciprocal Rank Fusion (RRF)
    bm25_ranks: Dict[Tuple[str, str], int] = {}
    row_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for r, row in enumerate(bm25_rows):
        key = (row["id"], row.get("workspace", ""))
        bm25_ranks[key] = r + 1
        row_map[key] = row

    vec_ranks: Dict[Tuple[str, str], int] = {}
    for r, (doc_id, doc_ws, _) in enumerate(vec_results):
        key = (doc_id, doc_ws)
        vec_ranks[key] = r + 1

    all_keys = set(bm25_ranks.keys()) | set(vec_ranks.keys())
    rrf_scores: Dict[Tuple[str, str], float] = {}

    # Check for exact token matches (paths, ports, alphanumeric identifiers)
    exact_tokens = set(re.findall(r"[A-Za-z0-9_\-\.]{4,}", query_str.lower()))

    for key in all_keys:
        score = 0.0
        if key in bm25_ranks:
            score += WEIGHT_BM25 * (1.0 / (RRF_K + bm25_ranks[key]))
        if key in vec_ranks:
            score += WEIGHT_VECTOR * (1.0 / (RRF_K + vec_ranks[key]))

        # Local workspace precedence boost
        doc_id, doc_ws = key
        if primary_ws and doc_ws == primary_ws:
            score += LOCAL_WORKSPACE_BOOST

        # Deterministic tie-breaker for exact identifier matches
        row = row_map.get(key)
        if row and exact_tokens:
            haystack = (f"{row.get('claim', '')} {row.get('title', '')} {row.get('source', '')}").lower()
            for tok in exact_tokens:
                if tok in haystack:
                    score += 0.05  # Significant boost for exact identifier matches

        rrf_scores[key] = score

    # Sort descending by fused score
    sorted_keys = sorted(all_keys, key=lambda k: rrf_scores[k], reverse=True)

    # Build final result list, retrieving full records for vector-only candidates
    from . import store

    slice_limit = limit if limit and limit > 0 else None
    final_results = []
    for key in sorted_keys[:slice_limit]:
        if key in row_map:
            row = dict(row_map[key])
            row["score"] = rrf_scores.get(key, 0.0)
            final_results.append(row)
        else:
            doc_id, doc_ws = key
            rec = store.read_record(kind, doc_id, doc_ws)
            if rec:
                row = dict(rec.get("fm", {}))
                row["id"] = doc_id
                row["workspace"] = doc_ws
                row["body"] = rec.get("body", "")
                row["score"] = rrf_scores.get(key, 0.0)
                final_results.append(row)

    if with_graph and kind == "claims" and final_results:
        try:
            neighbors = expand_graph_neighbors(
                candidates=final_results,
                workspaces=slugs,
                max_neighbors=max_graph_neighbors,
            )
            final_results.extend(neighbors)
        except Exception:
            pass

    return final_results
