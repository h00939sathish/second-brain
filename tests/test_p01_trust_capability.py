# -*- coding: utf-8 -*-
"""Verification suite for P0.1: Trust capability matrix and completion policy.

Acceptance Criteria (P0.1 Definition of Done):
- Explicit states for trusted witness, bootstrap, unavailable, and coordination-only.
- No weak evidence can auto-close work across all capability states.
- Completion policy enforces fail-closed behavior for untrusted receipts.
"""

import os
import unittest
from unittest import mock

import tests.harness as h
from brain import attest, board, coordination, events, evidence
from brain.errors import BrainError, UnverifiedEvidenceError


class TestP01TrustCapability(unittest.TestCase):

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("p01_gate")
        self.task = board.create_task("P0.1 test task", workspace=self.slug,
                                      agent="agy", status="running")

    def test_explicit_capability_states_defined(self):
        """Verify the 4 explicit trust capability states are defined."""
        self.assertEqual(
            attest.CAPABILITY_STATES,
            ("trusted_witness", "bootstrap", "unavailable", "coordination_only")
        )
        self.assertEqual(attest.CAPABILITY_TRUSTED_WITNESS, "trusted_witness")
        self.assertEqual(attest.CAPABILITY_BOOTSTRAP, "bootstrap")
        self.assertEqual(attest.CAPABILITY_UNAVAILABLE, "unavailable")
        self.assertEqual(attest.CAPABILITY_COORDINATION_ONLY, "coordination_only")

    def test_capability_detection_matrix(self):
        """Verify capability() returns expected state based on environment."""
        # 1. Default without root install -> bootstrap
        self.assertEqual("bootstrap", attest.capability())

        # 2. Coordination-only mode override
        with mock.patch.dict(os.environ, {"BRAIN_COORDINATION_ONLY": "1"}):
            self.assertEqual("coordination_only", attest.capability())

        # 3. Missing openssl -> unavailable
        with mock.patch("brain.attest._find_openssl", return_value=""):
            self.assertEqual("unavailable", attest.capability())

        # 4. Root install valid -> trusted_witness
        with mock.patch("brain.attest.installed", return_value=True), \
             mock.patch("brain.attest.trust_root_ok", return_value=(True, "anchor valid")):
            self.assertEqual("trusted_witness", attest.capability())

        # 5. Root install with mismatched anchor -> unavailable
        with mock.patch("brain.attest.installed", return_value=True), \
             mock.patch("brain.attest.trust_root_ok", return_value=(False, "mismatch")):
            self.assertEqual("unavailable", attest.capability())

    def test_coordination_only_disables_evidence_auto_completion(self):
        """Under coordination_only, evidence cannot auto-close; operator review signoff required."""
        session = coordination.start(agent="agy", workspace=self.slug,
                                     task_id=self.task["id"], files="src/app.py")
        coordination.end(session["id"], summary="finished",
                         workspace=self.slug, test_status="pytest: 10 passed")

        # Mock clean tree and record receipt
        with mock.patch("brain.evidence.check_working_tree", return_value=(True, [])), \
             mock.patch.dict(os.environ, {"BRAIN_COORDINATION_ONLY": "1"}):
            receipt = evidence.record_receipt(
                task_id=self.task["id"], command="pytest", exit_code=0,
                stdout="10 passed", workspace=self.slug, session_id=session["id"]
            )
            ok, why = evidence.verify_task(self.task["id"], workspace=self.slug)
            self.assertFalse(ok)
            self.assertIn("coordination-only mode active", why)
            self.assertIn("auto-completion is disabled", why)

    def test_unavailable_capability_disables_auto_completion(self):
        """When trust capability is unavailable, auto-completion is disabled."""
        session = coordination.start(agent="agy", workspace=self.slug,
                                     task_id=self.task["id"], files="src/app.py")
        coordination.end(session["id"], summary="finished",
                         workspace=self.slug, test_status="pytest: 10 passed")

        with mock.patch("brain.evidence.check_working_tree", return_value=(True, [])), \
             mock.patch("brain.attest._find_openssl", return_value=""):
            ok, why = evidence.verify_task(self.task["id"], workspace=self.slug)
            self.assertFalse(ok)
            self.assertIn("trust capability is unavailable", why)

    def test_trusted_witness_capability_refuses_bootstrap_receipt(self):
        """Under trusted_witness capability, bootstrap receipts cannot close tasks."""
        session = coordination.start(agent="agy", workspace=self.slug,
                                     task_id=self.task["id"], files="src/app.py")
        coordination.end(session["id"], summary="finished",
                         workspace=self.slug, test_status="pytest: 10 passed")

        with mock.patch("brain.evidence.check_working_tree", return_value=(True, [])):
            receipt = evidence.record_receipt(
                task_id=self.task["id"], command="pytest", exit_code=0,
                stdout="10 passed", workspace=self.slug, session_id=session["id"]
            )
            # Now simulate environment running under trusted_witness
            bootstrap_pub = attest.public_key_path()
            with mock.patch("brain.attest.installed", return_value=True), \
                 mock.patch("brain.attest.trust_root_ok", return_value=(True, "anchor valid")), \
                 mock.patch("brain.attest.public_key_path", return_value=bootstrap_pub):
                ok, why = evidence.verify_task(self.task["id"], workspace=self.slug)
                self.assertFalse(ok)
                self.assertIn("bootstrap trust cannot close cards under strict/witness release gate", why)

    def test_no_weak_evidence_can_auto_close(self):
        """Weak evidence (fabricated string, non-zero exit, no session) is rejected."""
        # 1. Fabricated test status string without receipt
        ok, why = evidence.verify_task(self.task["id"], workspace=self.slug,
                                       test_status_claimed="pytest: 12 passed")
        self.assertFalse(ok)
        self.assertIn("fabricated test status", why)

        # 2. Receipt with exit code != 0
        session = coordination.start(agent="agy", workspace=self.slug,
                                     task_id=self.task["id"], files="src/app.py")
        coordination.end(session["id"], summary="finished",
                         workspace=self.slug, test_status="pytest: 1 failed")
        with mock.patch("brain.evidence.check_working_tree", return_value=(True, [])):
            evidence.record_receipt(
                task_id=self.task["id"], command="pytest", exit_code=1,
                stderr="1 test failed", workspace=self.slug, session_id=session["id"]
            )
            ok, why = evidence.verify_task(self.task["id"], workspace=self.slug)
            self.assertFalse(ok)
            self.assertIn("failed with exit code 1", why)


if __name__ == "__main__":
    unittest.main()
