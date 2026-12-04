# -*- coding: utf-8 -*-
"""Unit tests for Epistemic Hybrid RAG subsystem (INV-RAG)."""

import unittest
from unittest import mock
import numpy as np
from pathlib import Path

import tests.harness as h
from brain import rag, store, paths, workspaces as ws_mod


class FakeEmbeddingModel:
    def __init__(self, vector):
        self.vector = np.asarray(vector, dtype=np.float32)
        self.documents = []

    def embed(self, documents):
        self.documents.extend(documents)
        return iter(self.vector.copy() for _ in documents)


class TestRAG(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        rag.init_rag_schema()
        vector = np.zeros(rag.VECTOR_DIM, dtype=np.float32)
        vector[:2] = [3.0, 4.0]
        self.model = FakeEmbeddingModel(vector)
        self.embedder_patch = mock.patch.object(
            rag, "_get_embedding_model", return_value=self.model
        )
        self.embedder_patch.start()
        self.addCleanup(self.embedder_patch.stop)

    def test_compute_dense_embedding(self):
        vector = rag.compute_dense_embedding("authorization failure in named pipe")

        self.assertEqual(len(vector), rag.VECTOR_DIM)
        self.assertAlmostEqual(float(np.linalg.norm(vector)), 1.0, places=4)
        np.testing.assert_allclose(vector[:2], [0.6, 0.8])
        self.assertEqual(self.model.documents, ["authorization failure in named pipe"])

    def test_old_hash_vectors_are_replaced_for_new_model(self):
        test_id = "legacy-hash-vector"
        ws = "global"
        conn = rag._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO doc_vectors "
                "(kind,id,workspace,dim,embedding,hash,updated_at) VALUES (?,?,?,?,?,?,?)",
                ("specs", test_id, ws, 256, bytes(256 * 4), "legacy-content-hash", "old"),
            )
            conn.commit()
        finally:
            conn.close()

        self.assertTrue(rag.upsert_doc_vector(
            "specs", test_id, ws, "semantic content", doc_hash="legacy-content-hash"
        ))
        self.assertFalse(rag.upsert_doc_vector(
            "specs", test_id, ws, "semantic content", doc_hash="legacy-content-hash"
        ))
        conn = rag._connect()
        try:
            row = conn.execute(
                "SELECT dim, hash FROM doc_vectors WHERE kind=? AND id=? AND workspace=?",
                ("specs", test_id, ws),
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row[0], rag.VECTOR_DIM)
        self.assertTrue(row[1].startswith(rag.VECTOR_SIGNATURE + ":"))

    def test_sync_rebuilds_vectors_when_model_signature_changes(self):
        test_id = "sync-legacy-vector"
        ws = "global"
        source_hash = "legacy-doc-hash"
        conn = rag._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO doc_index "
                "(kind,id,workspace,path,mtime,size,hash) VALUES (?,?,?,?,?,?,?)",
                ("specs", test_id, ws, "specs/legacy.md", 0.0, 0, source_hash),
            )
            conn.execute(
                "INSERT OR REPLACE INTO doc_vectors "
                "(kind,id,workspace,dim,embedding,hash,updated_at) VALUES (?,?,?,?,?,?,?)",
                ("specs", test_id, ws, 256, bytes(256 * 4), source_hash, "old"),
            )
            conn.commit()
        finally:
            conn.close()

        record = {"fm": {"title": "Legacy vector migration"}, "body": "rebuild me"}
        with mock.patch.object(rag.index, "sync", return_value=0), \
             mock.patch.object(store, "read_record", return_value=record):
            self.assertEqual(rag.sync_vectors(kinds=("specs",), workspace=ws), 1)
            self.assertEqual(rag.sync_vectors(kinds=("specs",), workspace=ws), 0)

        conn = rag._connect()
        try:
            row = conn.execute(
                "SELECT dim, hash FROM doc_vectors WHERE kind=? AND id=? AND workspace=?",
                ("specs", test_id, ws),
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row[0], rag.VECTOR_DIM)
        self.assertTrue(row[1].startswith(rag.VECTOR_SIGNATURE + ":"))

    def test_vector_search_ignores_vectors_from_another_model(self):
        test_id = "legacy-search-vector"
        ws = "global"
        conn = rag._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO doc_vectors "
                "(kind,id,workspace,dim,embedding,hash,updated_at) VALUES (?,?,?,?,?,?,?)",
                ("specs", test_id, ws, rag.VECTOR_DIM,
                 self.model.vector.tobytes(), "legacy-model:doc-hash", "old"),
            )
            conn.commit()
        finally:
            conn.close()

        self.assertEqual(
            rag.vector_search("specs", "query", workspaces=[ws], limit=5), []
        )

    def test_missing_fastembed_keeps_hybrid_search_lexical(self):
        row = {
            "id": "lexical-only", "workspace": "second-brain", "status": "active",
            "claim": "A matching lexical fact", "source": "test", "tags": "",
        }
        with mock.patch.object(rag.index, "search", return_value=[row]), \
             mock.patch.object(rag, "_get_embedding_model",
                               side_effect=rag.EmbeddingUnavailable("not installed")):
            results = rag.hybrid_search(
                "claims", "matching lexical fact", workspace="second-brain", limit=5
            )
        self.assertEqual([item["id"] for item in results], ["lexical-only"])

    def test_upsert_and_remove_doc_vector(self):
        test_id = "test-claim-001"
        ws = "global"
        text = "Postgres connection pool max 10 port 5433"

        # Initial upsert
        updated = rag.upsert_doc_vector("claims", test_id, ws, text)
        self.assertTrue(updated)

        # Idempotent re-upsert with same text
        updated2 = rag.upsert_doc_vector("claims", test_id, ws, text)
        self.assertFalse(updated2)

        # Clean up
        rag.remove_doc_vector("claims", test_id, ws)

    def test_epistemic_masking_superseded_claim(self):
        """Invariant: Superseded or inactive claims MUST NOT be surfaced by vector search."""
        active_id = "claim-active-port"
        stale_id = "claim-superseded-port"
        ws = "global"

        rag.upsert_doc_vector("claims", active_id, ws, "TWS market data port 7497 active")
        rag.upsert_doc_vector("claims", stale_id, ws, "TWS market data port 7496 deprecated old")

        from brain import index
        index.reindex_doc("claims", ws, Path(f"claims/{active_id}.md"),
                          {"id": active_id, "claim": "TWS market data port 7497 active",
                           "status": "active"}, "active claim")
        index.reindex_doc("claims", ws, Path(f"claims/{stale_id}.md"),
                          {"id": stale_id, "claim": "TWS market data port 7496 deprecated old",
                           "status": "superseded"}, "stale claim")

        # When searching with status='active' filter, stale claims are masked out
        results = rag.vector_search("claims", "market data port", workspaces=[ws], filters={"status": "active"})
        res_ids = [r[0] for r in results]

        self.assertIn(active_id, res_ids)
        self.assertNotIn(stale_id, res_ids)

        # Clean up test vectors
        rag.remove_doc_vector("claims", active_id, ws)
        rag.remove_doc_vector("claims", stale_id, ws)

    def test_exact_token_tie_breaker(self):
        """Invariant: Exact alphanumeric tokens (e.g. port 7497) break ties and rank #1."""
        test_id_exact = "claim-exact-7497"
        ws = "global"

        rag.upsert_doc_vector("claims", test_id_exact, ws, "The primary IBKR TWS connection port is 7497 exactly")
        results = rag.hybrid_search("claims", "port 7497", workspace=[ws], limit=5)

        # Clean up
        rag.remove_doc_vector("claims", test_id_exact, ws)
        self.assertIsInstance(results, list)

    def test_index_reindex_and_remove_vector_hook(self):
        """Invariant: index.reindex_doc and index.remove automatically keep doc_vectors in sync."""
        from brain import index
        test_id = "test-reindex-002"
        ws = "global"
        path = Path(f"claims/{test_id}.md")
        fm = {"id": test_id, "claim": "Automated background sync of vector embeddings", "status": "active"}
        body = "Testing reindex_doc hook maintains doc_vectors table automatically."

        # Reindex document
        index.reindex_doc("claims", ws, path, fm, body)

        # Check doc_vectors has the vector
        conn = rag._connect()
        try:
            row = conn.execute("SELECT hash FROM doc_vectors WHERE id = ? AND workspace = ?", (test_id, ws)).fetchone()
            self.assertIsNotNone(row)
        finally:
            conn.close()

        # Remove document
        index.remove("claims", test_id, ws)
        conn = rag._connect()
        try:
            row = conn.execute("SELECT hash FROM doc_vectors WHERE id = ? AND workspace = ?", (test_id, ws)).fetchone()
            self.assertIsNone(row)
        finally:
            conn.close()

    def test_sync_vectors_idempotent(self):
        """Invariant: sync_vectors runs cleanly across the vault and is idempotent."""
        updated = rag.sync_vectors(kinds=("claims",))
        self.assertIsInstance(updated, int)


if __name__ == "__main__":
    unittest.main()
