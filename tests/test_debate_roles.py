# -*- coding: utf-8 -*-
"""Debate loop uses the canonical role set (Phase 1)."""

import unittest

import tests.harness as h  # noqa: F401
from brain import const, debate_loop


class TestDebateRoles(unittest.TestCase):
    def test_round_roles_are_canonical_duties(self):
        self.assertEqual(const.ROLE_DUTIES, debate_loop.ROUND_ROLES)

    def test_every_seat_eligible_for_every_role(self):
        for declared in const.AGENT_ROLES.values():
            self.assertEqual(set(const.ROLES), debate_loop._ELIGIBLE.get(declared, set()))

    def test_tester_role_present(self):
        self.assertIn("tester", debate_loop.ROUND_ROLES)


if __name__ == "__main__":
    unittest.main()
