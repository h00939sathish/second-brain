# -*- coding: utf-8 -*-
"""Tests for P0.5: Shared application service boundary.

Spec: spec-20261114-ff40ce.
Covers:
1. Shared actor attribution and forgery rejection across CLI, HTTP, MCP.
2. Shared token auth verification.
3. Shared mutation lock context and concurrency gating.
4. Shared receipt recording service.
5. Shared canonical event emission service.
6. HTTP and MCP integration parity with shared service boundary.
"""

import io
import json
import os
import unittest
from unittest import mock

import tests.harness as h

from brain import app, board, cli, coordination, events, evidence, http, paths
from brain.errors import BrainError


class TestP05ApplicationService(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("p05-app-service")
        self.task = board.create_task("P0.5 verification", workspace=self.slug, agent="opencode")

    def test_actor_resolution_default_seat(self):
        """Actor resolves to declared BRAIN_AGENT seat when no explicit agent specified."""
        with mock.patch.dict(os.environ, {"BRAIN_AGENT": "agy"}):
            actor_label, seat = app.resolve_actor()
            self.assertEqual("seat:agy", actor_label)
            self.assertEqual("agy", seat)

    def test_actor_resolution_explicit_agent(self):
        """Explicit agent in body or argument resolves to agent:name."""
        with mock.patch.dict(os.environ, {}, clear=True):
            actor_label, seat = app.resolve_actor(explicit_agent="codex")
            self.assertEqual("agent:codex", actor_label)
            self.assertEqual("codex", seat)

            actor_label2, seat2 = app.resolve_actor(body={"agent": "opencode"})
            self.assertEqual("agent:opencode", actor_label2)
            self.assertEqual("opencode", seat2)

    def test_actor_resolution_rejects_forgery_conflict(self):
        """Conflicting explicit agent against declared BRAIN_AGENT raises BrainError under strict check."""
        with mock.patch.dict(os.environ, {"BRAIN_AGENT": "claude"}):
            with self.assertRaises(BrainError) as ctx:
                app.resolve_actor(explicit_agent="codex", strict_forgery_check=True)
            self.assertIn("cannot act as codex", str(ctx.exception))

    def test_token_auth_verification(self):
        """Bearer token verification is constant-time, rejecting invalid format or token."""
        token = "secret-token-12345"
        self.assertTrue(app.verify_token(f"Bearer {token}", token))
        self.assertFalse(app.verify_token(f"Bearer wrong-token", token))
        self.assertFalse(app.verify_token("Basic dXNlcjpwYXNz", token))
        self.assertFalse(app.verify_token("", token))

    def test_mutation_context_acquires_and_releases_lock(self):
        """mutation_context acquires vault lock for duration of context block."""
        with app.mutation_context(command="TEST_MUTATION", workspace=self.slug):
            status = app.check_lock_status()
            self.assertTrue(status["locked"])
            owner = status.get("owner") or {}
            self.assertEqual("TEST_MUTATION", owner.get("command") if isinstance(owner, dict) else owner)
        # Lock is released after block exits
        status_after = app.check_lock_status()
        self.assertFalse(status_after["locked"])

    def test_record_execution_receipt_service(self):
        """Shared receipt recording service generates valid receipt linked to task."""
        session = coordination.start(agent="opencode", workspace=self.slug,
                                     task_id=self.task["id"], files="brain/app.py")
        receipt = app.record_execution_receipt(
            task_id=self.task["id"],
            command="pytest tests/test_p05_application_service.py",
            exit_code=0,
            stdout="5 passed",
            workspace=self.slug,
            session_id=session["id"],
        )
        self.assertIn("receipt_id", receipt)
        self.assertEqual(receipt["task_id"], self.task["id"])
        self.assertEqual(receipt["exit_code"], 0)
        self.assertIn("attestation", receipt)

    def test_emit_canonical_event_service(self):
        """Shared event service emits valid events into sequence log."""
        ev = app.emit_canonical_event(
            event_type="STATE_MUTATION",
            stage="MUTATE",
            workspace=self.slug,
            task_id=self.task["id"],
            actor="agent:opencode",
            payload={"action": "service_boundary_test"},
        )
        self.assertEqual(ev["event_type"], "STATE_MUTATION")
        self.assertEqual(ev["actor"], "agent:opencode")

        read_back = events.read_events(workspace=self.slug, event_type="STATE_MUTATION")
        self.assertTrue(any(e["event_id"] == ev["event_id"] for e in read_back))

    def test_http_uses_shared_service_boundary(self):
        """HTTP handler delegates actor resolution and token check to app boundary."""
        handler = mock.Mock()
        handler.headers = {"Authorization": "Bearer test-valid-token"}
        with mock.patch("brain.http.ensure_token", return_value="test-valid-token"), \
             mock.patch("brain.http.allowed_origins", return_value=[]):
            handler._origin_allowed = mock.Mock(return_value=False)
            handler._error = mock.Mock()
            auth_ok = http.Handler._mutation_authorized(handler)
            self.assertTrue(auth_ok)

        # Test actor delegation
        with mock.patch.dict(os.environ, {"BRAIN_AGENT": "opencode"}):
            actor_label, seat = http.Handler._token_actor(handler, body={"agent": "opencode"})
            self.assertEqual("agent:opencode", actor_label)
            self.assertEqual("opencode", seat)


if __name__ == "__main__":
    unittest.main()
