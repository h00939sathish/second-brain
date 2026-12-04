# -*- coding: utf-8 -*-
"""Unit tests for Cross-Workspace Federated Epistemic RAG Routing & Scope Isolation (dec_20261121_61c872)."""

import unittest
from pathlib import Path
from brain import index, rag


class TestFederatedRAG(unittest.TestCase):
    def setUp(self):
        rag.init_rag_schema()

    def test_resolve_federated_scope(self):
        """Invariant: Tenant queries are locked to [primary_workspace, 'global']. Peer workspaces are excluded."""
        # 1. Single workspace string
        primary, scope = rag.resolve_federated_scope("titan")
        self.assertEqual(primary, "titan")
        self.assertEqual(scope, ["titan", "global"])

        # 2. Global workspace
        primary, scope = rag.resolve_federated_scope("global")
        self.assertEqual(primary, "global")
        self.assertEqual(scope, ["global"])

        # 3. Peer projects passed together without all_workspaces flag -> clamped to first + global
        primary, scope = rag.resolve_federated_scope(["titan", "bbrecon"])
        self.assertEqual(primary, "titan")
        self.assertEqual(scope, ["titan", "global"])
        self.assertNotIn("bbrecon", scope)

        # 4. Explicit all_workspaces
        primary, scope = rag.resolve_federated_scope("titan", all_workspaces=True)
        self.assertIn("global", scope)
        self.assertIn("titan", scope)

    def test_local_workspace_precedence_boost(self):
        """Invariant: Local workspace claims receive +0.02 priority boost over global claims."""
        local_ws = "titan-test-ws"
        token = "zq99dbconnectiontoken"

        local_id = "claim-local-db-cfg"
        global_id = "claim-global-db-cfg"

        # Index identical text in local and global
        rag.upsert_doc_vector("claims", local_id, local_ws, f"Database configuration {token} for service")
        index.reindex_doc(
            "claims",
            local_ws,
            Path(f"claims/{local_id}.md"),
            {"id": local_id, "claim": f"Database configuration {token} for service", "status": "active", "maturity": "provisional"},
            "Local body",
        )

        rag.upsert_doc_vector("claims", global_id, "global", f"Database configuration {token} for service")
        index.reindex_doc(
            "claims",
            "global",
            Path(f"claims/{global_id}.md"),
            {"id": global_id, "claim": f"Database configuration {token} for service", "status": "active", "maturity": "established"},
            "Global body",
        )

        try:
            results = rag.hybrid_search("claims", token, workspace=local_ws, limit=5)
            self.assertGreaterEqual(len(results), 2)
            # Local claim must rank #1 due to priority boost
            self.assertEqual(results[0]["id"], local_id)
            self.assertEqual(results[0]["workspace"], local_ws)
            # Global claim must rank #2
            self.assertEqual(results[1]["id"], global_id)
            self.assertEqual(results[1]["workspace"], "global")
            # Local score should exceed global score
            self.assertGreater(results[0]["score"], results[1]["score"])
        finally:
            rag.remove_doc_vector("claims", local_id, local_ws)
            index.remove("claims", local_id, local_ws)
            rag.remove_doc_vector("claims", global_id, "global")
            index.remove("claims", global_id, "global")

    def test_global_fallback_when_no_local_match(self):
        """Invariant: When no local claim exists, global established claim surfaces via fallback."""
        local_ws = "titan-test-ws"
        token = "uniquealphafallback987"
        global_id = "claim-global-fallback-01"

        rag.upsert_doc_vector("claims", global_id, "global", f"Standard fallback procedure {token}")
        index.reindex_doc(
            "claims",
            "global",
            Path(f"claims/{global_id}.md"),
            {"id": global_id, "claim": f"Standard fallback procedure {token}", "status": "active", "maturity": "established"},
            "Global fallback body",
        )

        try:
            results = rag.hybrid_search("claims", token, workspace=local_ws, limit=5)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["id"], global_id)
            self.assertEqual(results[0]["workspace"], "global")
        finally:
            rag.remove_doc_vector("claims", global_id, "global")
            index.remove("claims", global_id, "global")

    def test_cross_workspace_tenant_isolation(self):
        """Invariant: Claims in peer project workspace B must NEVER leak into queries from workspace A."""
        ws_a = "project-a-ws"
        ws_b = "project-b-ws"
        token = "secretisolatedtoken44"

        claim_b_id = "claim-peer-secret-01"
        rag.upsert_doc_vector("claims", claim_b_id, ws_b, f"Confidential internal notes on {token}")
        index.reindex_doc(
            "claims",
            ws_b,
            Path(f"claims/{claim_b_id}.md"),
            {"id": claim_b_id, "claim": f"Confidential internal notes on {token}", "status": "active"},
            "Secret body in project B",
        )

        try:
            # Query from Project A workspace
            results = rag.hybrid_search("claims", token, workspace=ws_a, limit=5)
            res_ids = [r["id"] for r in results]
            self.assertNotIn(claim_b_id, res_ids)

            # Query attempting to pass [ws_a, ws_b] without all_workspaces
            results_multi = rag.hybrid_search("claims", token, workspace=[ws_a, ws_b], limit=5)
            res_multi_ids = [r["id"] for r in results_multi]
            self.assertNotIn(claim_b_id, res_multi_ids)
        finally:
            rag.remove_doc_vector("claims", claim_b_id, ws_b)
            index.remove("claims", claim_b_id, ws_b)

    def test_epistemic_masking_provisional_foreign_claims(self):
        """Invariant: Provisional claims from 'global' are masked out from project workspace queries."""
        local_ws = "project-c-ws"
        token = "epistemicprovisionalforeigncheck55"

        prov_global_id = "claim-foreign-prov-01"
        est_global_id = "claim-foreign-est-01"

        # Global provisional claim
        rag.upsert_doc_vector("claims", prov_global_id, "global", f"Provisional finding on {token}")
        index.reindex_doc(
            "claims",
            "global",
            Path(f"claims/{prov_global_id}.md"),
            {"id": prov_global_id, "claim": f"Provisional finding on {token}", "status": "active", "maturity": "provisional"},
            "Provisional body",
        )

        # Global established claim
        rag.upsert_doc_vector("claims", est_global_id, "global", f"Established finding on {token}")
        index.reindex_doc(
            "claims",
            "global",
            Path(f"claims/{est_global_id}.md"),
            {"id": est_global_id, "claim": f"Established finding on {token}", "status": "active", "maturity": "established"},
            "Established body",
        )

        try:
            results = rag.hybrid_search("claims", token, workspace=local_ws, limit=5)
            res_ids = [r["id"] for r in results]
            # Established global claim must be admitted
            self.assertIn(est_global_id, res_ids)
            # Provisional global claim must be masked out
            self.assertNotIn(prov_global_id, res_ids)
        finally:
            rag.remove_doc_vector("claims", prov_global_id, "global")
            index.remove("claims", prov_global_id, "global")
            rag.remove_doc_vector("claims", est_global_id, "global")
            index.remove("claims", est_global_id, "global")


if __name__ == "__main__":
    unittest.main()
