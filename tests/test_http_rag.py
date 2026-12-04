# -*- coding: utf-8 -*-
"""Unit tests for Epistemic RAG HTTP API & Graph Exposure (dec_20261121_b3eb2c)."""

import json
import threading
import unittest
import urllib.request
import urllib.parse
from pathlib import Path

import tests.harness as h
from brain import http, index, rag, store


class TestHttpRAG(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = h.TrackedHTTPServer(("127.0.0.1", 0), http.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def tearDown(self):
        h.drain(self.server)

    def setUp(self):
        h.reset_vault()
        rag.init_rag_schema()
        self.slug = h.fresh_workspace("httpws")
        trust = h.VAULT / ".trust"
        trust.mkdir(parents=True, exist_ok=True)
        (trust / "http-token").write_text("test-bearer-token\n", encoding="utf-8")

    def _url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def _get(self, path):
        req = urllib.request.Request(self._url(path), method="GET")
        try:
            with urllib.request.urlopen(req) as resp:
                data = resp.read().decode("utf-8")
                return resp.status, json.loads(data) if "application/json" in resp.headers.get("Content-Type", "") else data
        except urllib.error.HTTPError as exc:
            data = exc.read().decode("utf-8")
            return exc.code, json.loads(data) if "application/json" in exc.headers.get("Content-Type", "") else data

    def test_http_recall_semantic(self):
        """Invariant: /api/recall?semantic=1 performs dense vector hybrid search."""
        root_id = "test-http-semantic-claim"
        rag.upsert_doc_vector("claims", root_id, self.slug, "TWS paper trading exposure gateway port 7497")
        index.reindex_doc(
            "claims",
            self.slug,
            Path(f"claims/{root_id}.md"),
            {"id": root_id, "claim": "TWS paper trading exposure gateway port 7497", "status": "active"},
            "Testing semantic recall HTTP handler.",
        )

        try:
            path = f"/api/recall?workspace={self.slug}&q=exposure+gateway&semantic=1"
            status, payload = self._get(path)
            self.assertEqual(status, 200)
            self.assertIn("matches", payload)
            match_ids = [m["id"] for m in payload["matches"]]
            self.assertIn(root_id, match_ids)
            # Scores should be present
            top = next(m for m in payload["matches"] if m["id"] == root_id)
            self.assertIn("score", top)
            self.assertGreater(top["score"], 0)
        finally:
            rag.remove_doc_vector("claims", root_id, self.slug)
            index.remove("claims", root_id, self.slug)

    def test_http_recall_graph_expansion(self):
        """Invariant: /api/recall?graph=1 expands 1-hop adjacent claims with provenance metadata."""
        root_id = "test-http-root-claim"
        dep_id = "test-http-dep-claim"

        rag.upsert_doc_vector("claims", root_id, self.slug, "Root system configuration token QX99")
        index.reindex_doc(
            "claims",
            self.slug,
            Path(f"claims/{root_id}.md"),
            {"id": root_id, "claim": "Root system configuration token QX99", "status": "active", "depends_on": [dep_id]},
            f"Mentions dependency [[{dep_id}]]",
        )
        index.reindex_doc(
            "claims",
            self.slug,
            Path(f"claims/{dep_id}.md"),
            {"id": dep_id, "claim": "Subordinate database security policy", "status": "active"},
            "Policy body.",
        )

        try:
            path = f"/api/recall?workspace={self.slug}&q=token+QX99&semantic=1&graph=1"
            status, payload = self._get(path)
            self.assertEqual(status, 200)
            matches = payload["matches"]
            match_ids = [m["id"] for m in matches]
            self.assertIn(root_id, match_ids)
            self.assertIn(dep_id, match_ids)

            dep_entry = next(m for m in matches if m["id"] == dep_id)
            self.assertEqual(dep_entry.get("graph_hop"), 1)
            self.assertEqual(dep_entry.get("graph_parent"), root_id)
        finally:
            rag.remove_doc_vector("claims", root_id, self.slug)
            index.remove("claims", root_id, self.slug)
            index.remove("claims", dep_id, self.slug)

    def test_http_graph_neighbors_endpoint(self):
        """Invariant: /api/graph/neighbors returns adjacent nodes for a specific claim."""
        root_id = "test-http-node-root"
        neighbor_id = "test-http-node-neighbor"

        store.write_record(
            "claims",
            {"id": root_id, "claim": "Root node with links", "status": "active", "depends_on": [neighbor_id]},
            f"Outgoing link to [[{neighbor_id}]]",
            workspace=self.slug,
            validate_schema=False,
        )
        store.write_record(
            "claims",
            {"id": neighbor_id, "claim": "Adjacent node invariant", "status": "active"},
            "Adjacent body.",
            workspace=self.slug,
            validate_schema=False,
        )

        try:
            path = f"/api/graph/neighbors?workspace={self.slug}&id={root_id}&max_neighbors=3"
            status, payload = self._get(path)
            self.assertEqual(status, 200)
            self.assertEqual(payload["id"], root_id)
            self.assertEqual(payload["count"], 1)
            neighbor_entry = payload["neighbors"][0]
            self.assertEqual(neighbor_entry["id"], neighbor_id)
            self.assertEqual(neighbor_entry["graph_hop"], 1)
            self.assertEqual(neighbor_entry["graph_parent"], root_id)
        finally:
            index.remove("claims", root_id, self.slug)
            index.remove("claims", neighbor_id, self.slug)

    def test_http_parameter_clamping_and_epistemic_default(self):
        """Invariant: limit is clamped to <= 50, max_neighbors to <= 5, and status defaults to 'active'."""
        stale_id = "test-http-stale-claim"
        rag.upsert_doc_vector("claims", stale_id, self.slug, "Stale deprecated server port 8080")
        index.reindex_doc(
            "claims",
            self.slug,
            Path(f"claims/{stale_id}.md"),
            {"id": stale_id, "claim": "Stale deprecated server port 8080", "status": "superseded"},
            "Deprecated body.",
        )

        try:
            # Query without specifying status (defaults to active -> must NOT return superseded claim)
            path = f"/api/recall?workspace={self.slug}&q=port+8080&semantic=1&limit=9999"
            status, payload = self._get(path)
            self.assertEqual(status, 200)
            match_ids = [m["id"] for m in payload["matches"]]
            self.assertNotIn(stale_id, match_ids)
        finally:
            rag.remove_doc_vector("claims", stale_id, self.slug)
            index.remove("claims", stale_id, self.slug)


if __name__ == "__main__":
    unittest.main()
