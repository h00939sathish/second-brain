# -*- coding: utf-8 -*-
"""Phase 3: council-mandate authority (attested decision -> scoped route -> burn)."""

import json
import os
import sys
import unittest
from unittest import mock

import tests.harness as h  # noqa: F401  (must import first: redirects the vault)
from brain import attest, board, const, deliberation, grants, topology, workspaces as ws_mod
from brain.errors import TopologyError

SEATS_YAML = """
seats:
  qoder:
    role: orchestrator
    edges:
      - {kind: delegates_to, to: opencode}
  opencode:
    role: builder
    edges: []
  agy:
    role: reviewer
    edges: []
council_grants:
  allowed_roles: [orchestrator, builder, reviewer]
  max_ttl_seconds: 900
  max_mandates_per_decision: 2
"""


def _write_topology(slug, text=SEATS_YAML):
    path = ws_mod.workspace_dir(slug) / const.META_DIR / "topology.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _authorized_decision(slug, elected=None):
    """Drive the real Phase 2 path to an AUTHORIZED, sealed decision."""
    task = board.create_task(title="Council task", workspace=slug,
                             coordination_required=True, agent="opencode")
    ctx = deliberation.open_room(task["id"], workspace=slug, mode="council",
                                 participants=["qoder", "opencode", "agy"])
    deliberation.submit_proposal(task["id"], agent="opencode", plan=["do it"],
                                 files_expected=["brain/x.py"], workspace=slug)
    deliberation.post_message(task["id"], sender="agy", msg_type="ACKNOWLEDGEMENT",
                              body="agree", workspace=slug)
    deliberation.post_message(task["id"], sender="qoder", msg_type="ACKNOWLEDGEMENT",
                              body="proceed", workspace=slug)
    rdir = deliberation.room_dir(task["id"], slug)
    ctx["elected_roles"] = elected or {"qoder": "orchestrator",
                                       "opencode": "builder", "agy": "reviewer"}
    (rdir / "context.json").write_text(json.dumps(ctx, indent=2), encoding="utf-8")
    res = deliberation.adjudicate(task["id"], workspace=slug)
    assert res["ok"], res
    return task["id"], res["decision"]


class TestPolicy(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase3")

    def test_policy_accessor_returns_none_when_absent(self):
        _write_topology(self.slug, SEATS_YAML.split("council_grants:")[0])
        self.assertIsNone(topology.council_policy(self.slug))
        self.assertIsNone(topology.council_policy("no-such-workspace"))

    def test_unknown_role_in_policy_is_refused(self):
        bad = SEATS_YAML.replace("[orchestrator, builder, reviewer]",
                                 "[orchestrator, wizard]")
        _write_topology(self.slug, bad)
        with self.assertRaises(TopologyError):
            topology.load(self.slug)

    def test_non_positive_bounds_are_refused(self):
        for key in ("max_ttl_seconds", "max_mandates_per_decision"):
            _write_topology(self.slug, SEATS_YAML.replace(f"{key}: 900", f"{key}: 0")
                            .replace(f"{key}: 2", f"{key}: 0"))
            with self.assertRaises(TopologyError, msg=key):
                topology.load(self.slug)

    def test_valid_policy_is_returned(self):
        _write_topology(self.slug)
        policy = topology.council_policy(self.slug)
        self.assertEqual(policy["allowed_roles"], ["orchestrator", "builder", "reviewer"])
        self.assertEqual(policy["max_ttl_seconds"], 900)


class TestDecisionAttestation(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase3")

    def test_adjudicated_decision_is_attested_and_loadable(self):
        tid, decision = _authorized_decision(self.slug)
        self.assertEqual(decision["status"], "AUTHORIZED")
        self.assertIn("attestation", decision)
        on_disk = deliberation.load_decision(decision["decision_id"], self.slug)
        self.assertIsNotNone(on_disk)
        self.assertEqual(attest.VERIFIED, attest.verify(on_disk))
        self.assertEqual(on_disk["task_id"], tid)

    def test_tampered_decision_is_forged(self):
        tid, decision = _authorized_decision(self.slug)
        path = deliberation.room_dir(tid, self.slug) / "decision.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["adjudicator"] = "someone-else"
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        self.assertEqual(attest.FORGED,
                         attest.verify(deliberation.load_decision(decision["decision_id"],
                                                                  self.slug)))

    def test_unknown_decision_id_returns_none(self):
        self.assertIsNone(deliberation.load_decision("dec_19990101_000000", self.slug))

    def test_elected_role_reads_room_context(self):
        tid, _ = _authorized_decision(self.slug)
        self.assertEqual(deliberation.elected_role(tid, "agy", self.slug), "reviewer")
        self.assertEqual(deliberation.elected_role(tid, "nobody", self.slug), "")
        self.assertEqual(deliberation.elected_role("t-00000000-000000", "agy", self.slug), "")
