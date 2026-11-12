# -*- coding: utf-8 -*-
"""Verification suite for trust boundary and evidence release gate (Task 2 / t-20261112-3c70a8).

Acceptance criteria:
- Bootstrap evidence cannot close a card when strict trust boundary is enforced.
- Unsupported / uninstalled Windows evidence is clearly reported.
- --force is reasoned and audited (requires explicit non-empty notes).
- Active/finished session is strictly required.
- Witness and process-boundary behavior is deterministic on Windows.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tests.harness as h
from brain import attest, board, coordination, events, evidence, workspaces as ws_mod
from brain.errors import BrainError, ReviewGate, UnverifiedEvidenceError
from brain.paths import VAULT


class TestEvidenceReleaseGate(unittest.TestCase):

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("ev_gate")
        self.task = board.create_task("Test task for trust gate", workspace=self.slug,
                                      agent="agy", status="running")

    def test_find_openssl_resolution(self):
        """Verify _find_openssl resolves openssl binary without requiring manual PATH changes."""
        binary = attest._find_openssl()
        self.assertTrue(binary, "openssl binary was not resolved")
        self.assertTrue(os.path.isfile(binary), f"Resolved openssl path does not exist: {binary}")

    def test_strict_trust_boundary_fails_closed_on_bootstrap_evidence(self):
        """Bootstrap evidence fails closed when strict release gate (require_installed_trust) is enforced."""
        session = coordination.start(agent="agy", workspace=self.slug,
                                     task_id=self.task["id"], files="src/test.py")
        coordination.end(session["id"], summary="finished",
                         workspace=self.slug, test_status="pytest: 5 passed")

        receipt = evidence.record_receipt(
            task_id=self.task["id"],
            command="pytest tests/test_demo.py",
            exit_code=0,
            stdout="5 passed in 0.12s",
            workspace=self.slug,
            session_id=session["id"],
        )
        self.assertEqual("bootstrap", receipt.get("_trust_mode"))

        # Under strict release gate, bootstrap trust fails closed
        ok, why = evidence.verify_task(self.task["id"], workspace=self.slug,
                                       require_installed_trust=True)
        self.assertFalse(ok)
        self.assertIn("bootstrap trust cannot close cards under strict release gate", why)

        # Audit event was recorded
        rejections = events.read_events(workspace=self.slug, event_type="EVIDENCE_REJECTED",
                                        task_id=self.task["id"])
        self.assertTrue(len(rejections) >= 1)

    def test_installed_trust_receipt_passes_strict_gate(self):
        """Receipt signed with installed trust passes strict release gate."""
        session = coordination.start(agent="agy", workspace=self.slug,
                                     task_id=self.task["id"], files="src/test.py")
        coordination.end(session["id"], summary="finished",
                         workspace=self.slug, test_status="pytest: 5 passed")

        attest.ensure_bootstrap_keypair()
        bootstrap_key = attest.private_key_path()
        bootstrap_pub = attest.public_key_path()
        with mock.patch("brain.attest.installed", return_value=True), \
             mock.patch("brain.attest.trust_root_ok", return_value=(True, "anchor valid")), \
             mock.patch("brain.attest.signer_identity_ok", return_value=True), \
             mock.patch("brain.attest.private_key_path", return_value=bootstrap_key), \
             mock.patch("brain.attest.public_key_path", return_value=bootstrap_pub):
            receipt = evidence.record_receipt(
                task_id=self.task["id"],
                command="pytest tests/test_demo.py",
                exit_code=0,
                stdout="5 passed in 0.12s",
                workspace=self.slug,
                session_id=session["id"],
            )

            ok, why = evidence.verify_task(self.task["id"], workspace=self.slug,
                                           require_installed_trust=True)
            self.assertTrue(ok, f"Expected verified with installed trust, got: {why}")
            self.assertIn("verified execution receipt", why)



    def test_force_move_requires_reasoned_notes(self):
        """Force move without notes is refused: --force requires an explicit, audited reason."""
        os.environ["BRAIN_BYPASS"] = "1"
        try:
            with self.assertRaises(BrainError) as ctx:
                board.move(self.task["id"], "done", workspace=self.slug, force=True, notes="")
            self.assertIn("--force requires an explicit, audited reason", str(ctx.exception))

            # With reasoned notes, it succeeds and records audit event
            result = board.move(self.task["id"], "done", workspace=self.slug, force=True,
                                notes="Operator manually signed off test receipt offline due to airgap")
            self.assertEqual("done", result["status"])

            force_events = events.read_events(workspace=self.slug,
                                              event_type="FORCE_MOVE_AUTHORIZED",
                                              task_id=self.task["id"])
            self.assertTrue(len(force_events) >= 1)
            self.assertIn("Operator manually signed off", force_events[0]["payload"]["reason"])
        finally:
            os.environ.pop("BRAIN_BYPASS", None)

    def test_done_move_requires_active_or_finished_session(self):
        """Moving to done without any session linked to task is refused."""
        unlinked_task = board.create_task("Unlinked task", workspace=self.slug,
                                          agent="agy", status="running")
        with self.assertRaises(BrainError) as ctx:
            board.move(unlinked_task["id"], "done", workspace=self.slug)
        self.assertIn("cannot reach [done]", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
