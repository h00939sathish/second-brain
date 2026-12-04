# -*- coding: utf-8 -*-
"""Unit tests for 1-Hop Graph-RAG Traversal & Epistemic Wikilink Expansion (dec_20261121_693e31)."""

import unittest
from pathlib import Path
from brain import index, rag


class TestGraphRAG(unittest.TestCase):
    def setUp(self):
        rag.init_rag_schema()

    def test_extract_links_causal_priority_and_deduplication(self):
        """Invariant: depends_on and supersedes frontmatter takes priority over body wikilinks."""
        record = {
            "id": "claim-root-001",
            "fm": {
                "depends_on": ["claim-causal-dep-1", "workspaces/second-brain/claims/claim-causal-dep-2.md"],
                "supersedes": "claim-superseded-old",
            },
            "body": (
                "Refer to [[claim-body-link-1]] and [[claim-body-link-2|Display Title]] as well as "
                "[[claim-causal-dep-1]] duplicate link and section [[claim-body-link-3#section-1]]."
            ),
        }

        links = rag.extract_links(record)

        # Expected priority: causal frontmatter first, then body wikilinks (deduplicated)
        expected = [
            "claim-causal-dep-1",
            "claim-causal-dep-2",
            "claim-superseded-old",
            "claim-body-link-1",
            "claim-body-link-2",
            "claim-body-link-3",
        ]
        self.assertEqual(links, expected)

    def test_expand_graph_neighbors_epistemic_masking_and_filtering(self):
        """Invariant: Only active claims are expanded. Inactive claims and dangling/non-claim links are filtered."""
        ws = "global"
        root_id = "test-graph-root"
        active_id = "test-graph-active-neighbor"
        stale_id = "test-graph-stale-neighbor"

        # Index active neighbor
        index.reindex_doc(
            "claims",
            ws,
            Path(f"claims/{active_id}.md"),
            {"id": active_id, "claim": "Active upstream database invariant", "status": "active", "maturity": "established"},
            "Body of active neighbor",
        )
        # Index stale neighbor
        index.reindex_doc(
            "claims",
            ws,
            Path(f"claims/{stale_id}.md"),
            {"id": stale_id, "claim": "Old superseded database config", "status": "superseded", "maturity": "provisional"},
            "Body of stale neighbor",
        )

        try:
            candidates = [
                {
                    "id": root_id,
                    "score": 0.020,
                    "fm": {"depends_on": [active_id, stale_id, "non-existent-claim-id", "spec-20261120-ea936b"]},
                    "body": "Mentions [[dangling-wikilink-404]]",
                }
            ]

            neighbors = rag.expand_graph_neighbors(candidates, workspaces=[ws], max_neighbors=5)

            neighbor_ids = [n["id"] for n in neighbors]
            # Must include active neighbor
            self.assertIn(active_id, neighbor_ids)
            # Must NOT include stale neighbor (epistemic masking)
            self.assertNotIn(stale_id, neighbor_ids)
            # Must NOT include non-existent claims or dangling links
            self.assertNotIn("non-existent-claim-id", neighbor_ids)
            self.assertNotIn("spec-20261120-ea936b", neighbor_ids)
            self.assertNotIn("dangling-wikilink-404", neighbor_ids)

            # Check decay scoring and metadata
            active_neighbor = next(n for n in neighbors if n["id"] == active_id)
            self.assertEqual(active_neighbor["graph_hop"], 1)
            self.assertEqual(active_neighbor["graph_parent"], root_id)
            self.assertAlmostEqual(active_neighbor["score"], round(0.020 * 0.7, 6))
        finally:
            index.remove("claims", active_id, ws)
            index.remove("claims", stale_id, ws)

    def test_expand_graph_neighbors_anti_cycle_guard(self):
        """Invariant: Reciprocal links between candidates and duplicate links do not cause loops or duplicate rows."""
        ws = "global"
        cand_a_id = "test-cycle-cand-a"
        cand_b_id = "test-cycle-cand-b"
        shared_neighbor_id = "test-cycle-shared-neighbor"

        index.reindex_doc(
            "claims",
            ws,
            Path(f"claims/{cand_a_id}.md"),
            {"id": cand_a_id, "claim": "Candidate A", "status": "active"},
            f"Links to [[{cand_b_id}]] and [[{shared_neighbor_id}]]",
        )
        index.reindex_doc(
            "claims",
            ws,
            Path(f"claims/{cand_b_id}.md"),
            {"id": cand_b_id, "claim": "Candidate B", "status": "active"},
            f"Links reciprocally back to [[{cand_a_id}]] and [[{shared_neighbor_id}]]",
        )
        index.reindex_doc(
            "claims",
            ws,
            Path(f"claims/{shared_neighbor_id}.md"),
            {"id": shared_neighbor_id, "claim": "Shared Neighbor", "status": "active"},
            "Terminal neighbor",
        )

        try:
            candidates = [
                {"id": cand_a_id, "score": 0.030, "body": f"[[{cand_b_id}]] [[{shared_neighbor_id}]]"},
                {"id": cand_b_id, "score": 0.025, "body": f"[[{cand_a_id}]] [[{shared_neighbor_id}]]"},
            ]

            neighbors = rag.expand_graph_neighbors(candidates, workspaces=[ws], max_neighbors=10)

            # Cand B must NOT be expanded from Cand A (since Cand B is already a candidate)
            # Cand A must NOT be expanded from Cand B
            # Shared neighbor must appear exactly ONCE
            neighbor_ids = [n["id"] for n in neighbors]
            self.assertEqual(neighbor_ids, [shared_neighbor_id])
            self.assertEqual(len(neighbors), 1)
        finally:
            index.remove("claims", cand_a_id, ws)
            index.remove("claims", cand_b_id, ws)
            index.remove("claims", shared_neighbor_id, ws)

    def test_hard_graph_budget_capping(self):
        """Invariant: Maximum number of neighbors is bounded by max_neighbors parameter."""
        ws = "global"
        root_id = "test-budget-root"
        neighbor_ids = [f"test-budget-neighbor-{i}" for i in range(5)]

        for nid in neighbor_ids:
            index.reindex_doc(
                "claims",
                ws,
                Path(f"claims/{nid}.md"),
                {"id": nid, "claim": f"Neighbor {nid}", "status": "active"},
                "Neighbor body",
            )

        try:
            candidates = [
                {
                    "id": root_id,
                    "score": 0.020,
                    "fm": {"depends_on": neighbor_ids},
                }
            ]

            # Request cap of 2 neighbors
            neighbors = rag.expand_graph_neighbors(candidates, workspaces=[ws], max_neighbors=2)
            self.assertEqual(len(neighbors), 2)
            self.assertEqual([n["id"] for n in neighbors], neighbor_ids[:2])
        finally:
            for nid in neighbor_ids:
                index.remove("claims", nid, ws)

    def test_hybrid_search_with_graph_integration(self):
        """Invariant: hybrid_search with with_graph=True appends graph neighbors with decayed score."""
        ws = "global"
        root_id = "test-hs-root-claim"
        linked_id = "test-hs-linked-claim"

        # Unique token for hybrid search
        unique_token = "zxyq987alpha"

        rag.upsert_doc_vector("claims", root_id, ws, f"Primary finding for {unique_token}")
        index.reindex_doc(
            "claims",
            ws,
            Path(f"claims/{root_id}.md"),
            {"id": root_id, "claim": f"Primary finding for {unique_token}", "status": "active", "depends_on": [linked_id]},
            f"Details on {unique_token} [[{linked_id}]]",
        )

        index.reindex_doc(
            "claims",
            ws,
            Path(f"claims/{linked_id}.md"),
            {"id": linked_id, "claim": "Linked invariant required by root", "status": "active"},
            "Detailed dependency body",
        )

        try:
            # Search without graph
            results_no_graph = rag.hybrid_search("claims", unique_token, workspace=[ws], with_graph=False)
            ids_no_graph = [r["id"] for r in results_no_graph]
            self.assertIn(root_id, ids_no_graph)
            self.assertNotIn(linked_id, ids_no_graph)

            # Search with graph
            results_with_graph = rag.hybrid_search("claims", unique_token, workspace=[ws], with_graph=True, max_graph_neighbors=2)
            ids_with_graph = [r["id"] for r in results_with_graph]
            self.assertIn(root_id, ids_with_graph)
            self.assertIn(linked_id, ids_with_graph)

            # Verify the linked neighbor has graph metadata
            linked_result = next(r for r in results_with_graph if r["id"] == linked_id)
            self.assertEqual(linked_result.get("graph_hop"), 1)
            self.assertEqual(linked_result.get("graph_parent"), root_id)
        finally:
            rag.remove_doc_vector("claims", root_id, ws)
            index.remove("claims", root_id, ws)
            index.remove("claims", linked_id, ws)


if __name__ == "__main__":
    unittest.main()
