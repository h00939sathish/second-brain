# -*- coding: utf-8 -*-
"""Tests for P2.1 Authorized Controls in brain.http (spec-20261114-ff40ce)."""

import json
import os
import unittest
from unittest import mock

import tests.harness as h
from brain import board, coordination, daemon, evidence, http, store
from brain.errors import BrainError


class TestAuthorizedControls(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("controls")
        self.task = board.create_task(
            title="Control test task",
            workspace=self.slug,
            agent="opencode",
            files="test.py",
        )
        self.task_id = self.task["id"]

    def _handler(self):
        handler = http.Handler.__new__(http.Handler)
        handler.headers = {"Host": "127.0.0.1:3000"}
        return handler

    def test_terminate_control_ends_active_sessions_and_closes_task(self):
        session = coordination.start(
            agent="opencode",
            workspace=self.slug,
            task_id=self.task_id,
            files="test.py",
        )
        handler = self._handler()
        with mock.patch.dict(os.environ, {"BRAIN_BYPASS": "1"}):
            res = handler._terminate(self.task_id, {"workspace": self.slug}, "operator")

        self.assertEqual(res["status"], "done")
        ended_session = store.read_record("sessions", session["id"], self.slug)
        self.assertEqual(ended_session["fm"]["status"], "ended")

    def test_retry_control_refuses_unbacked_retry_under_bootstrap_trust(self):
        handler = self._handler()
        with mock.patch("brain.evidence.witness_available", return_value=False):
            with self.assertRaises(BrainError) as ctx:
                handler._task_retry(self.task_id, {"workspace": self.slug}, "operator")
            self.assertIn("unbacked automatic retry is disabled", str(ctx.exception))

    def test_retry_control_allows_forced_retry_under_bootstrap_trust(self):
        handler = self._handler()
        with mock.patch("brain.evidence.witness_available", return_value=False):
            res = handler._task_retry(self.task_id, {"workspace": self.slug, "force": True}, "operator")
            self.assertEqual(res["status"], "ready")

    def test_pause_control_halts_active_session_and_blocks_task(self):
        session = coordination.start(
            agent="opencode",
            workspace=self.slug,
            task_id=self.task_id,
            files="test.py",
        )
        handler = self._handler()
        res = handler._task_pause(self.task_id, {"workspace": self.slug}, "operator")

        self.assertEqual(res["status"], "blocked")
        ended_session = store.read_record("sessions", session["id"], self.slug)
        self.assertEqual(ended_session["fm"]["status"], "ended")

    def test_revalidate_control_returns_needs_revalidation(self):
        handler = self._handler()
        res = handler._task_revalidate(self.task_id, {"workspace": self.slug}, "operator")
        self.assertEqual(res["status"], "needs_revalidation")
        self.assertEqual(res["action"], "revalidate")

    def test_approve_and_reject_review_gate_controls(self):
        # Move task to review
        board.move(self.task_id, "review", workspace=self.slug, notes="ready for review")
        handler = self._handler()

        # Test reject returns to ready
        reject_res = handler._task_reject(self.task_id, {"workspace": self.slug, "reason": "needs fixes"}, "agy")
        self.assertEqual(reject_res["status"], "ready")

        # Move back to review
        board.move(self.task_id, "review", workspace=self.slug, notes="ready for review again")

        # Test approve moves to done with audited bypass
        with mock.patch.dict(os.environ, {"BRAIN_BYPASS": "1"}):
            approve_res = handler._task_approve(
                self.task_id,
                {"workspace": self.slug, "notes": "LGTM approved by operator", "force": True},
                "agy",
            )
            self.assertEqual(approve_res["status"], "done")


if __name__ == "__main__":
    unittest.main()
