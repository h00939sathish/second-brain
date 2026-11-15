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


if __name__ == "__main__":
    unittest.main()
