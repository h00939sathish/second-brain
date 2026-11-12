# -*- coding: utf-8 -*-
import unittest

import tests.harness as h
from brain import coordination, store


class SweepAllWorkspaces(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slugs = [h.fresh_workspace("sweepa"), h.fresh_workspace("sweepb")]

    def abandon(self, slug):
        session = coordination.start(agent="opencode", workspace=slug, files="src/a.py")
        record = store.read_record("sessions", session["id"], slug)
        record["fm"]["updated"] = "2020-01-01T00:00:00Z"
        store.update_record("sessions", record, workspace=slug)
        return session["id"]

    def test_all_workspaces_expires_sessions_outside_the_cwd_workspace(self):
        ids = [self.abandon(slug) for slug in self.slugs]
        h.run("sweep", "--all-workspaces")
        still_active = [s["id"] for s in coordination.list_sessions(
            all_workspaces=True, active_only=True)]
        for session_id in ids:
            self.assertNotIn(session_id, still_active)

    def test_plain_sweep_stays_scoped_to_one_workspace(self):
        ids = [self.abandon(slug) for slug in self.slugs]
        h.run("sweep", "-w", self.slugs[0])
        still_active = [s["id"] for s in coordination.list_sessions(
            all_workspaces=True, active_only=True)]
        self.assertNotIn(ids[0], still_active)
        self.assertIn(ids[1], still_active)


if __name__ == "__main__":
    unittest.main()
