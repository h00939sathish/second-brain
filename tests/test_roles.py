# -*- coding: utf-8 -*-
"""Canonical role vocabulary (Phase 1)."""

import unittest

import tests.harness as h  # noqa: F401  (redirects vault before brain import)
from brain import const


class TestCanonicalRoles(unittest.TestCase):
    def test_roles_is_the_canonical_ordered_set(self):
        self.assertEqual(
            ("orchestrator", "planner", "builder", "reviewer", "tester"),
            const.ROLES,
        )

    def test_squad_roles_repointed_at_canonical(self):
        self.assertEqual(const.ROLES, const.SQUAD_ROLES)

    def test_default_squad_covers_every_canonical_role(self):
        self.assertEqual(set(const.ROLES), set(const.DEFAULT_SQUAD_ROLES))

    def test_role_duties_cover_every_canonical_role(self):
        self.assertEqual(set(const.ROLES), set(const.ROLE_DUTIES))
        for role in const.ROLES:
            self.assertTrue(const.ROLE_DUTIES[role].strip())

    def test_legacy_names_absent_from_canonical(self):
        self.assertNotIn("lead", const.ROLES)
        self.assertNotIn("qa", const.ROLES)


class TestSquadMigration(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("roles-mig")

    def test_legacy_squad_yaml_migrates_to_canonical(self):
        from brain import squad
        squad.save_squad({"name": "old", "roles": {
            "lead": "claude", "builder": "codex", "reviewer": "agy", "qa": "opencode",
        }}, self.slug)
        # Force legacy names onto disk to simulate a pre-Phase-1 file; agents
        # deliberately differ from the defaults so only real migration passes.
        path = squad.squad_path(self.slug)
        path.write_text(
            "name: old\nroles:\n  lead: hermes\n  builder: codex\n"
            "  reviewer: agy\n  qa: crush\n", encoding="utf-8")
        loaded = squad.load_squad(self.slug)
        self.assertEqual("hermes", loaded["roles"]["orchestrator"])
        self.assertEqual("crush", loaded["roles"]["tester"])
        self.assertNotIn("lead", loaded["roles"])
        self.assertNotIn("qa", loaded["roles"])

    def test_route_stage_uses_canonical_roles(self):
        from brain import squad
        squad.save_squad({"name": "r", "roles": {
            "orchestrator": "claude", "planner": "codex", "builder": "opencode",
            "reviewer": "agy", "tester": "crush",
        }}, self.slug)
        self.assertEqual("claude", squad.route_stage("planning", self.slug))
        self.assertEqual("opencode", squad.route_stage("running", self.slug))
        self.assertEqual("agy", squad.route_stage("review", self.slug))
        self.assertEqual("crush", squad.route_stage("done", self.slug))


class TestRoleOf(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("roles-of")

    def test_role_of_returns_canonical_from_squad(self):
        from brain import board, squad
        squad.save_squad({"name": "x", "roles": {
            "orchestrator": "claude", "planner": "codex", "builder": "opencode",
            "reviewer": "agy", "tester": "crush",
        }}, self.slug)
        self.assertEqual("orchestrator", board.role_of("claude", self.slug))
        self.assertEqual("tester", board.role_of("crush", self.slug))

    def test_role_of_falls_back_to_affinity(self):
        from brain import board
        # Unconfigured squad → affinity from AGENT_ROLES.
        self.assertEqual("builder", board.role_of("opencode", self.slug))


if __name__ == "__main__":
    unittest.main()
