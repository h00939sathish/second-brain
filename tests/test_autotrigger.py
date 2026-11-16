# -*- coding: utf-8 -*-
"""Phase 4: hard cards debate, elect roles, then dispatch the elected builder."""

import json
import os
import sys
import unittest
from unittest import mock

import tests.harness as h  # noqa: F401  (must import first: redirects the vault)
from brain import (board, const, coordination, debate_loop, deliberation, dispatch,
                   grants, topology, workspaces as ws_mod)

# Denying topology: qoder has no routing edges, so a hard card needs a mandate.
SEATS_YAML = """
seats:
  qoder:
    role: orchestrator
    edges: []
  opencode:
    role: builder
    edges: []
  agy:
    role: reviewer
    edges: []
council_grants:
  allowed_roles: [orchestrator, planner, builder, reviewer, tester]
  max_ttl_seconds: 900
  max_mandates_per_decision: 2
"""

# Allowing topology: qoder may dispatch opencode and agy over signed edges.
ALLOWING_YAML = SEATS_YAML.replace(
    "  qoder:\n    role: orchestrator\n    edges: []",
    "  qoder:\n    role: orchestrator\n    edges:\n"
    "      - {kind: delegates_to, to: opencode}\n"
    "      - {kind: delegates_to, to: agy}",
)

HARD_TITLE = "implement migration pipeline"   # 3 keywords -> score 3 -> hard
EASY_TITLE = "fix typo in readme"


def _write_topology(slug, text=SEATS_YAML):
    path = ws_mod.workspace_dir(slug) / const.META_DIR / "topology.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _seat(agent, role="builder", healthy=True, busy=False):
    return debate_loop.Seat(agent=agent, declared_role=role, healthy=healthy, busy=busy)


def _authorize(slug, task_id, elected=None):
    """Drive the real room + adjudicate path to an AUTHORIZED sealed decision."""
    ctx = deliberation.open_room(task_id, workspace=slug, mode="council",
                                 participants=["qoder", "opencode", "agy"])
    deliberation.submit_proposal(task_id, agent="opencode", plan=["do it"],
                                 files_expected=["brain/x.py"], workspace=slug)
    deliberation.post_message(task_id, sender="agy", msg_type="ACKNOWLEDGEMENT",
                              body="agree", workspace=slug)
    deliberation.post_message(task_id, sender="qoder", msg_type="ACKNOWLEDGEMENT",
                              body="proceed", workspace=slug)
    rdir = deliberation.room_dir(task_id, slug)
    ctx["elected_roles"] = elected or {"qoder": "orchestrator",
                                       "opencode": "builder", "agy": "reviewer"}
    (rdir / "context.json").write_text(json.dumps(ctx, indent=2), encoding="utf-8")
    res = deliberation.adjudicate(task_id, workspace=slug)
    assert res["ok"], res
    return res["decision"]


class TestDecisionLookups(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase4")
        _write_topology(self.slug)

    def test_decision_for_task_is_none_before_adjudication(self):
        task = board.create_task(title="Council task", workspace=self.slug,
                                 coordination_required=True, agent="opencode")
        self.assertIsNone(deliberation.decision_for_task(task["id"], self.slug))

    def test_decision_for_task_reads_the_sealed_decision(self):
        task = board.create_task(title="Council task", workspace=self.slug,
                                 coordination_required=True, agent="opencode")
        decision = _authorize(self.slug, task["id"])
        found = deliberation.decision_for_task(task["id"], self.slug)
        self.assertEqual(found["decision_id"], decision["decision_id"])
        self.assertEqual(found["status"], "AUTHORIZED")

    def test_elected_seat_maps_role_to_agent(self):
        decision = {"elected_roles": {"qoder": "orchestrator", "opencode": "builder"}}
        self.assertEqual(deliberation.elected_seat(decision, "builder"), "opencode")
        self.assertEqual(deliberation.elected_seat(decision, "tester"), "")
        self.assertEqual(deliberation.elected_seat({}, "builder"), "")
