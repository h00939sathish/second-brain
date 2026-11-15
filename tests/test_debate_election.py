# -*- coding: utf-8 -*-
"""Phase 2: debate -> decision -> elected roles."""

import json
import os
import unittest
from unittest import mock

import tests.harness as h  # noqa: F401  (must import first: redirects the vault)
from brain import board, const, debate_loop, deliberation
from brain.errors import BrainError


def _seat(agent, role="builder", healthy=True, busy=False):
    return debate_loop.Seat(agent=agent, declared_role=role, healthy=healthy, busy=busy)


class OpenRoomLiveParticipants(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase2")

    def test_open_room_uses_live_available_seats(self):
        task = board.create_task(title="Live council", workspace=self.slug,
                                 coordination_required=True)
        seats = [_seat("opencode"), _seat("agy", "reviewer"),
                 _seat("codex", "planner", healthy=False)]
        with mock.patch.object(debate_loop, "probe_all", return_value=seats), \
             mock.patch.object(debate_loop, "busy_agents", return_value={"agy"}):
            ctx = deliberation.open_room(task["id"], workspace=self.slug)
        self.assertEqual(ctx["required_participants"], ["opencode"])

    def test_open_room_refuses_when_no_live_seats(self):
        task = board.create_task(title="Empty council", workspace=self.slug,
                                 coordination_required=True)
        with mock.patch.object(debate_loop, "probe_all", return_value=[]), \
             mock.patch.object(debate_loop, "busy_agents", return_value=set()):
            with self.assertRaises(BrainError):
                deliberation.open_room(task["id"], workspace=self.slug)

    def test_explicit_participants_bypass_probe(self):
        task = board.create_task(title="Explicit", workspace=self.slug,
                                 coordination_required=True)
        with mock.patch.object(debate_loop, "probe_all",
                               side_effect=AssertionError("must not probe when participants given")):
            ctx = deliberation.open_room(task["id"], workspace=self.slug,
                                         participants=["codex", "claude"])
        self.assertEqual(ctx["required_participants"], ["claude", "codex"])


class ElectRoles(unittest.TestCase):
    def test_first_claim_wins_and_busy_skipped(self):
        seats = [_seat("opencode"), _seat("agy", "reviewer"),
                 _seat("codex", "planner", busy=True)]
        with mock.patch.object(debate_loop, "self_select",
                               side_effect=["builder", "reviewer"]) as sel:
            elected = debate_loop.elect_roles(seats, "q")
        self.assertEqual(elected, {"opencode": "builder", "agy": "reviewer"})
        self.assertEqual(sel.call_count, 2)  # the busy seat is never asked

    def test_stops_when_all_roles_claimed(self):
        seats = [_seat(f"a{i}") for i in range(7)]
        with mock.patch.object(debate_loop, "self_select",
                               side_effect=list(const.ROLES) + ["builder", "builder"]):
            elected = debate_loop.elect_roles(seats, "q")
        self.assertEqual(len(elected), len(const.ROLES))
        self.assertEqual(set(elected.values()), set(const.ROLES))


class RunForTask(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase2")
        self.task = board.create_task(title="Hard card", workspace=self.slug,
                                      agent="opencode", files=["brain/x.py"],
                                      coordination_required=True)

    def test_debate_mirrors_turns_and_elects(self):
        seats = [_seat("opencode"), _seat("agy", "reviewer"), _seat("codex", "planner")]
        turns = {"builder": "build plan", "reviewer": "objection: add tests",
                 "planner": "the plan"}
        with mock.patch.object(debate_loop, "probe_all", return_value=seats), \
             mock.patch.object(debate_loop, "busy_agents", return_value=set()), \
             mock.patch.object(debate_loop, "self_select",
                               side_effect=["builder", "reviewer", "planner"] * 2), \
             mock.patch.object(debate_loop, "take_turn",
                               side_effect=lambda s, r, q, t: turns[r]):
            res = debate_loop.run_for_task(self.task["id"], workspace=self.slug, rounds=1)
        self.assertEqual(res["status"], "DEBATED")
        self.assertEqual(res["elected_roles"],
                         {"opencode": "builder", "agy": "reviewer", "codex": "planner"})
        room = deliberation.get_room(self.task["id"], self.slug)
        self.assertEqual(room["context"]["mode"], "council")
        self.assertEqual(room["context"]["required_participants"],
                         ["agy", "codex", "opencode"])
        self.assertEqual(room["context"]["elected_roles"], res["elected_roles"])
        types = [m["type"] for m in room["messages"]]
        self.assertIn("PROPOSAL", types)
        self.assertIn("OBJECTION", types)
        self.assertIn("ACKNOWLEDGEMENT", types)
        self.assertTrue(room["proposals"])

    def test_blocks_with_fewer_than_two_live_seats(self):
        with mock.patch.object(debate_loop, "probe_all", return_value=[_seat("opencode")]), \
             mock.patch.object(debate_loop, "busy_agents", return_value=set()):
            res = debate_loop.run_for_task(self.task["id"], workspace=self.slug)
        self.assertEqual(res["status"], "BLOCKED")
        self.assertEqual(res["elected_roles"], {})
        self.assertFalse(deliberation.has_room(self.task["id"], self.slug))
