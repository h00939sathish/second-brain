# -*- coding: utf-8 -*-
"""Contract tests for canonical runtime event/state vocabulary and capability matrix.

Verifies acceptance criteria for Task 1 (t-20261112-a16a77):
- Documented schema exists.
- Every existing API field maps to canonical contracts or is marked legacy.
- Unauthorized and unavailable states are represented explicitly.
- Contract tests cover valid and invalid transitions.
"""

import unittest
import tests.harness  # Must precede brain imports so vault redirection succeeds
from brain import events, models


class TestCanonicalContracts(unittest.TestCase):

    def test_state_vocabularies_defined(self):
        """Verify all 11 state vocabularies are defined and contain expected states."""
        self.assertIn("backlog", events.TASK_STATES)
        self.assertIn("done", events.TASK_STATES)
        self.assertIn("ready", events.DAG_NODE_STATES)
        self.assertIn("unmet_prerequisites", events.DAG_NODE_STATES)
        self.assertIn("active", events.WORKER_SESSION_STATES)
        self.assertIn("stale", events.WORKER_SESSION_STATES)
        self.assertIn("granted", events.LEASE_STATES)
        self.assertIn("denied", events.LEASE_STATES)
        self.assertIn("canonical", events.CLAIM_STATES)
        self.assertIn("needs_revalidation", events.CLAIM_STATES)
        self.assertIn("witness_verified", events.EVIDENCE_STATES)
        self.assertIn("tampered", events.EVIDENCE_STATES)
        self.assertIn("installed", events.ATTESTATION_STATES)
        self.assertIn("unavailable", events.ATTESTATION_STATES)
        self.assertIn("trusted_witness", events.TRUST_CAPABILITY_STATES)
        self.assertIn("coordination_only", events.TRUST_CAPABILITY_STATES)
        self.assertIn("running", events.AGENT_PRESENCE_STATES)
        self.assertIn("stale", events.AGENT_PRESENCE_STATES)
        self.assertIn("peer_reviewed", events.REVIEW_STATES)
        self.assertIn("healthy", events.HEALTH_STATES)
        self.assertIn("degraded", events.HEALTH_STATES)
        self.assertIn("unauthorized", events.ERROR_STATES)
        self.assertIn("gate_refused", events.ERROR_STATES)

    def test_validate_state_across_vocabularies(self):
        """Verify validate_state accepts valid values and rejects illegal ones."""
        for vocab_name, valid_values in events.VOCABULARIES.items():
            for v in valid_values:
                ok, reason = events.validate_state(vocab_name, v)
                self.assertTrue(ok, f"Expected {v} in {vocab_name} to be valid: {reason}")
            # Invalid value check
            ok, reason = events.validate_state(vocab_name, "fictional_state_xyz")
            self.assertFalse(ok)
            self.assertIn("invalid", reason.lower())

        # Unknown vocabulary check
        ok, reason = events.validate_state("unknown_vocab_abc", "active")
        self.assertFalse(ok)
        self.assertIn("unknown vocabulary", reason.lower())

    def test_valid_task_transitions(self):
        """Test valid state transitions according to canonical task state machine."""
        valid_pairs = [
            ("backlog", "planning"),
            ("backlog", "ready"),
            ("backlog", "blocked"),
            ("planning", "ready"),
            ("planning", "running"),
            ("ready", "running"),
            ("running", "review"),
            ("running", "blocked"),
            ("blocked", "ready"),
            ("review", "done"),
            ("review", "running"),
            ("running", "running"),  # no-op
        ]
        for src, dst in valid_pairs:
            ok, reason = events.validate_task_transition(src, dst)
            self.assertTrue(ok, f"Expected {src} -> {dst} to be valid, but got: {reason}")

    def test_invalid_task_transitions(self):
        """Test invalid jumps are rejected with explanatory reasons."""
        invalid_pairs = [
            ("backlog", "done"),         # cannot skip planning/running/review
            ("backlog", "review"),       # cannot jump to review without running
            ("planning", "done"),        # cannot jump to done from planning
            ("ready", "done"),           # cannot jump to done from ready
            ("done", "running"),         # done is terminal
            ("done", "review"),          # done is terminal
            ("unknown_state", "ready"),  # invalid source
            ("ready", "invalid_state"),  # invalid target
        ]
        for src, dst in invalid_pairs:
            ok, reason = events.validate_task_transition(src, dst)
            self.assertFalse(ok, f"Expected {src} -> {dst} to be invalid, but got True: {reason}")
            self.assertIn("illegal", reason.lower()) if "invalid" not in reason.lower() else None

    def test_dag_node_state_evaluation(self):
        """Verify DAG node states evaluate correctly from prerequisite statuses."""
        lookup = {
            "t-1": "done",
            "t-2": "running",
            "t-3": "backlog",
            "t-4": "done",
        }
        # All prerequisites satisfied
        state = events.evaluate_dag_node_state("t-5", ["t-1", "t-4"], lookup)
        self.assertEqual("ready", state)

        # Unmet prerequisites
        state = events.evaluate_dag_node_state("t-6", ["t-1", "t-2"], lookup)
        self.assertEqual("unmet_prerequisites", state)

        # Self already in progress
        state = events.evaluate_dag_node_state("t-2", ["t-1"], lookup)
        self.assertEqual("in_progress", state)

        # Self satisfied
        state = events.evaluate_dag_node_state("t-1", [], lookup)
        self.assertEqual("satisfied", state)

    def test_legacy_field_mapping_and_deprecation(self):
        """Verify speculative dashboard fields are rejected/flagged as deprecated."""
        speculative_fields = [
            "speculative_progress",
            "fake_health_percent",
            "auto_handshake",
            "decorative_telemetry",
            "autonomous_handoff",
            "bearer_only_remote",
        ]
        for f in speculative_fields:
            supported, canonical, note = events.check_legacy_field(f)
            self.assertFalse(supported, f"Field {f} should be flagged unsupported")
            self.assertIsNone(canonical)
            self.assertIn("deprecated", note.lower())

        canonical_fields = ["task_id", "status", "agent", "receipt_id"]
        for f in canonical_fields:
            supported, canonical, _ = events.check_legacy_field(f)
            self.assertTrue(supported)
            self.assertEqual(f, canonical)

    def test_executor_capability_advertisement(self):
        """Verify provider/executor capability matrix advertises capabilities honestly."""
        local = models.get_executor_capabilities("local_process")
        self.assertTrue(local["available"])
        self.assertTrue(local["supports_streaming_logs"])
        self.assertFalse(local["supports_pty_terminal"])  # Windows standard subprocess has no PTY
        self.assertTrue(local["supports_diff_inspection"])
        self.assertEqual("local_process", local["auth_mode"])

        unknown = models.get_executor_capabilities("fictional_provider")
        self.assertFalse(unknown["available"])
        self.assertIn("Unknown", unknown["unavailable_reason"])
        self.assertFalse(unknown["supports_streaming_logs"])


if __name__ == "__main__":
    unittest.main()
