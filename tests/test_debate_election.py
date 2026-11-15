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
