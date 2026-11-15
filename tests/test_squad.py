# -*- coding: utf-8 -*-
"""Tests for Declarative Squads (squad.yaml and brain squad CLI)."""

import unittest

import tests.harness as h
from brain import const, squad
from brain.errors import BrainError


class TestSquad(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("squad")

    def test_default_squad_loadout_when_unconfigured(self):
        sq = squad.load_squad(self.slug)
        self.assertFalse(sq["configured"])
        self.assertEqual("claude", sq["roles"]["orchestrator"])
        self.assertEqual("codex", sq["roles"]["builder"])
        self.assertEqual("agy", sq["roles"]["reviewer"])
        self.assertEqual("opencode", sq["roles"]["tester"])
        self.assertEqual("codex", sq["roles"]["planner"])

    def test_save_and_load_squad(self):
        data = {
            "name": "titan-core",
            "roles": {
                "orchestrator": "opencode",
                "builder": "codex",
                "reviewer": "agy",
                "tester": "claude",
            },
        }
        res = squad.save_squad(data, self.slug)
        self.assertTrue(res["configured"])

        loaded = squad.load_squad(self.slug)
        self.assertTrue(loaded["configured"])
        self.assertEqual("titan-core", loaded["name"])
        self.assertEqual("opencode", loaded["roles"]["orchestrator"])
        self.assertEqual("claude", loaded["roles"]["tester"])

    def test_set_role_updates_configuration(self):
        squad.save_squad({"name": "test-team", "roles": {}}, self.slug)
        squad.set_role("reviewer", "claude", self.slug)
        agent = squad.get_agent("reviewer", self.slug)
        self.assertEqual("claude", agent)

    def test_invalid_role_rejected(self):
        with self.assertRaises(BrainError):
            squad.set_role("cheerleader", "claude", self.slug)

    def test_route_stage_maps_kanban_to_squad_roles(self):
        squad.save_squad({
            "name": "routing-team",
            "roles": {
                "orchestrator": "claude",
                "builder": "codex",
                "reviewer": "agy",
                "tester": "opencode",
            }
        }, self.slug)

        self.assertEqual("claude", squad.route_stage("planning", self.slug))
        self.assertEqual("claude", squad.route_stage("backlog", self.slug))
        self.assertEqual("codex", squad.route_stage("running", self.slug))
        self.assertEqual("codex", squad.route_stage("ready", self.slug))
        self.assertEqual("agy", squad.route_stage("review", self.slug))
        self.assertEqual("opencode", squad.route_stage("done", self.slug))

    def test_cli_squad_commands(self):
        # 1. show default
        code, out, err = h.run("squad", "-w", self.slug, expect=0)
        self.assertIn("default (unconfigured)", out)
        self.assertIn("orchestrator", out)
        self.assertIn("claude", out)

        # 2. init
        code, out, err = h.run("squad", "init", "--name", "alpha-pod", "-w", self.slug, expect=0)
        self.assertIn("initialized squad 'alpha-pod'", out)

        # 3. set
        code, out, err = h.run("squad", "set", "builder", "agy", "-w", self.slug, expect=0)
        self.assertIn("role 'builder' set to 'agy'", out)

        # 4. show configured
        code, out, err = h.run("squad", "-w", self.slug, expect=0)
        self.assertIn("declared", out)
        self.assertIn("alpha-pod", out)
        self.assertIn("agy", out)

    def test_agent_availability_reports_idle_and_busy(self):
        from brain import coordination
        avail = squad.agent_availability(self.slug)
        self.assertTrue(avail["opencode"]["is_available"])
        self.assertEqual("idle", avail["opencode"]["state"])

        # Start a session for opencode
        s = coordination.start(agent="opencode", workspace=self.slug, task="Refactor auth")
        avail2 = squad.agent_availability(self.slug)
        self.assertFalse(avail2["opencode"]["is_available"])
        self.assertIn("busy", avail2["opencode"]["state"])
        self.assertEqual(1, avail2["opencode"]["active_session_count"])
        # claude is still idle
        self.assertTrue(avail2["claude"]["is_available"])
        self.assertEqual("idle", avail2["claude"]["state"])

    def test_decide_roles_elects_available_agents_when_assignee_is_busy(self):
        from brain import coordination
        squad.save_squad({
            "name": "test-team",
            "roles": {"orchestrator": "claude", "builder": "opencode", "reviewer": "agy", "tester": "crush"}
        }, self.slug)
        # opencode is busy
        coordination.start(agent="opencode", workspace=self.slug, task="Auditing core")
        res = squad.decide_roles(self.slug)
        # Builder should NOT be opencode since opencode is busy
        self.assertNotEqual("opencode", res["roles"]["builder"])
        self.assertIn(res["roles"]["builder"], ["claude", "crush", "freebuff", "codex", "gemini", "agy"])
        self.assertIn("opencode", res["reasons"]["builder"])

    def test_claim_role_updates_and_emits_event(self):
        res = squad.claim_role("builder", "crush", workspace=self.slug, reason="stepping in")
        self.assertEqual("crush", res["roles"]["builder"])
        self.assertEqual("crush", squad.get_agent("builder", self.slug))

    def test_route_stage_auto_balances_when_agent_busy(self):
        from brain import coordination
        squad.save_squad({
            "name": "busy-team",
            "roles": {"orchestrator": "codex", "builder": "opencode", "reviewer": "agy", "tester": "claude"}
        }, self.slug)
        # Initially opencode is idle
        self.assertEqual("opencode", squad.route_stage("ready", self.slug))
        # opencode becomes busy
        coordination.start(agent="opencode", workspace=self.slug, task="Heavy task")
        routed = squad.route_stage("ready", self.slug)
        self.assertNotEqual("opencode", routed)

    def test_cli_role_commands(self):
        # 1. role show
        code, out, err = h.run("role", "-w", self.slug, expect=0)
        self.assertIn("Agents available right now", out)
        self.assertIn("Seat", out)
        self.assertIn("Role", out)

        # 2. role claim
        code, out, err = h.run("role", "claim", "builder", "--agent", "claude", "--reason", "taking over", "-w", self.slug, expect=0)
        self.assertIn("claimed role 'builder'", out)

        # 3. role auto
        code, out, err = h.run("role", "auto", "-w", self.slug, expect=0)
        self.assertIn("Autonomous role decision", out)

        # 4. seat table format
        code, out, err = h.run("seat", "-w", self.slug, expect=0)
        self.assertIn("SEATS in", out)
        self.assertIn("Current state", out)


if __name__ == "__main__":
    unittest.main()
