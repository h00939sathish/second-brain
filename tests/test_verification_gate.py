# -*- coding: utf-8 -*-
"""Unit tests for Automated Epistemic RAG Task Pre-Review Verification Gate (dec_20261121_b4c556)."""

import unittest
from pathlib import Path
from brain import coordination, index, rag, store, verification


class TestVerificationGate(unittest.TestCase):
    def setUp(self):
        rag.init_rag_schema()

    def test_is_test_status_passing(self):
        """Invariant: Test status parser correctly evaluates pass and fail assertions."""
        self.assertTrue(verification.is_test_status_passing("pytest: 5 passed in test_example.py"))
        self.assertTrue(verification.is_test_status_passing("Ran 10 tests in 2.1s - OK"))
        self.assertTrue(verification.is_test_status_passing("5 passed, 0 failed, 0 errors"))
        self.assertTrue(verification.is_test_status_passing("OK (failures=0, errors=0)"))
        self.assertTrue(verification.is_test_status_passing("Green: all 12 passed"))

        self.assertFalse(verification.is_test_status_passing(""))
        self.assertFalse(verification.is_test_status_passing("FAILED (failures=2)"))
        self.assertFalse(verification.is_test_status_passing("pytest: 4 passed, 1 failed"))
        self.assertFalse(verification.is_test_status_passing("SyntaxError: invalid syntax"))
        self.assertFalse(verification.is_test_status_passing("no tests executed"))

    def test_verify_task_gate_missing_task(self):
        """Invariant: Verification gate fails cleanly if task record does not exist."""
        passed, msg, _ = verification.verify_task_gate("t-non-existent-999")
        self.assertFalse(passed)
        self.assertIn("not found", msg)

    def test_verify_task_gate_no_session(self):
        """Invariant: Gate refuses tasks without an active or finished session linked to it."""
        ws = "global"
        task_id = "t-test-no-session-001"

        store.write_record(
            "tasks",
            {"id": task_id, "title": "Task without session", "status": "running"},
            "Task body",
            workspace=ws,
            validate_schema=False,
        )

        try:
            passed, msg, details = verification.verify_task_gate(task_id, workspace=ws)
            self.assertFalse(passed)
            self.assertIn("No session linked", msg)
        finally:
            store.delete_record("tasks", task_id, ws)

    def test_verify_task_gate_failing_or_missing_test_status(self):
        """Invariant: Gate refuses tasks whose session lacks verified passing tests."""
        ws = "global"
        task_id = "t-test-failing-tests-002"
        sess_id = "s-test-session-failing-002"

        store.write_record(
            "tasks",
            {"id": task_id, "title": "Task with failing tests", "status": "running"},
            "Task body",
            workspace=ws,
            validate_schema=False,
        )
        store.write_record(
            "sessions",
            {
                "id": sess_id,
                "agent": "agy",
                "task_id": task_id,
                "status": "ended",
                "test_status": "FAILED (failures=1)",
            },
            "Session body",
            workspace=ws,
            validate_schema=False,
        )

        try:
            passed, msg, _ = verification.verify_task_gate(task_id, workspace=ws)
            self.assertFalse(passed)
            self.assertIn("lacks verified passing test status", msg)
        finally:
            store.delete_record("tasks", task_id, ws)
            store.delete_record("sessions", sess_id, ws)

    def test_verify_task_gate_success(self):
        """Invariant: Gate passes when session has verified passing tests and active spec/invariants."""
        ws = "global"
        task_id = "t-test-task-passing-003"
        sess_id = "s-test-session-passing-003"
        spec_id = "spec-test-valid-003"

        store.write_record(
            "specs",
            {"id": spec_id, "title": "Valid Specification", "status": "in_progress"},
            "Spec requirements",
            workspace=ws,
            validate_schema=False,
        )
        store.write_record(
            "tasks",
            {
                "id": task_id,
                "title": "Configured database connection pool",
                "status": "running",
                "spec_id": spec_id,
                "files": ["brain/db.py"],
            },
            "Task implementation",
            workspace=ws,
            validate_schema=False,
        )
        store.write_record(
            "sessions",
            {
                "id": sess_id,
                "agent": "agy",
                "task_id": task_id,
                "status": "ended",
                "test_status": "pytest: 10 passed in test_db.py",
            },
            "Session implementation log",
            workspace=ws,
            validate_schema=False,
        )

        try:
            passed, msg, details = verification.verify_task_gate(task_id, workspace=ws)
            self.assertTrue(passed)
            self.assertIn("passed", msg)
            self.assertEqual(details["test_status"], "pytest: 10 passed in test_db.py")
            self.assertIn(sess_id, details["sessions"])
        finally:
            store.delete_record("tasks", task_id, ws)
            store.delete_record("sessions", sess_id, ws)
            store.delete_record("specs", spec_id, ws)

    def test_verify_task_gate_force_bypass(self):
        """Invariant: Operator can bypass verification gate using --force and mandatory --notes."""
        ws = "global"
        task_id = "t-test-task-bypass-004"

        store.write_record(
            "tasks",
            {"id": task_id, "title": "Urgent documentation hotfix", "status": "running"},
            "Doc fix",
            workspace=ws,
            validate_schema=False,
        )

        try:
            # Force without notes must fail
            passed_no_notes, msg_no_notes, _ = verification.verify_task_gate(task_id, workspace=ws, force=True, notes="")
            self.assertFalse(passed_no_notes)
            self.assertIn("--force requires --notes", msg_no_notes)

            # Force with notes must succeed and flag audit bypass
            passed, msg, details = verification.verify_task_gate(
                task_id, workspace=ws, force=True, notes="Documentation only change, tests not required"
            )
            self.assertTrue(passed)
            self.assertTrue(details["bypassed"])
            self.assertIn("bypassed", msg)
        finally:
            store.delete_record("tasks", task_id, ws)


if __name__ == "__main__":
    unittest.main()
