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


class TestRunForTaskObservers(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase4")
        _write_topology(self.slug)

    def test_extra_participants_join_the_room_and_take_no_turn(self):
        task = board.create_task(title="Wide council", workspace=self.slug,
                                 agent="opencode")
        seats = [_seat("opencode", "builder"), _seat("agy", "reviewer")]
        with mock.patch.object(debate_loop, "probe_all", return_value=seats), \
             mock.patch.object(debate_loop, "busy_agents", return_value=set()), \
             mock.patch.object(debate_loop, "take_turn", return_value="ok"), \
             mock.patch.object(debate_loop, "self_select",
                               side_effect=["builder", "reviewer", "builder", "reviewer"]):
            res = debate_loop.run_for_task(task["id"], workspace=self.slug, rounds=1,
                                           extra_participants=["qoder"])
        self.assertEqual(res["status"], "DEBATED")
        room = deliberation.get_room(task["id"], self.slug)
        self.assertIn("qoder", room["context"]["required_participants"])
        self.assertEqual(room["context"]["elected_roles"],
                         {"opencode": "builder", "agy": "reviewer"})
        self.assertIn("qoder", {m["sender"] for m in room["messages"]})
        self.assertNotIn("qoder", {r["agent"] for r in res["rounds"]})


from brain import autotrigger


class TestClassify(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase4")

    def _task(self, title, body=""):
        created = board.create_task(title=title, workspace=self.slug, agent="opencode")
        _slug, task = board.get_task(created["id"], self.slug)  # the {"fm": ...} record
        if body:
            task["body"] = body
        return task

    def test_hard_title_is_complex(self):
        hard, score, signals = autotrigger.classify(self._task(HARD_TITLE))
        self.assertTrue(hard)
        self.assertGreaterEqual(score, 3)
        self.assertTrue(signals)

    def test_easy_title_is_not_complex(self):
        hard, score, _ = autotrigger.classify(self._task(EASY_TITLE))
        self.assertFalse(hard)
        self.assertLess(score, 3)

    def test_body_is_part_of_the_complexity_input(self):
        hard, _score, signals = autotrigger.classify(
            self._task("tidy up", body="refactor the database schema"))
        self.assertTrue(hard)
        self.assertIn("keywords(3)", signals[0])

    def test_risk_defaults_to_normal(self):
        self.assertEqual(autotrigger.council_risk(self._task(EASY_TITLE)), "normal")


class TestRunCouncil(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase4")
        _write_topology(self.slug)

    def test_normal_risk_runs_two_rounds_without_the_caller(self):
        task = board.create_task(title=HARD_TITLE, workspace=self.slug, agent="opencode")
        with mock.patch.object(autotrigger.debate_loop, "run_for_task",
                               return_value={"status": "DEBATED"}) as run:
            res = autotrigger.run_council(task["id"], self.slug, "qoder", "normal")
        self.assertEqual(res["status"], "DEBATED")
        self.assertEqual(run.call_args.kwargs["rounds"], 2)
        self.assertIsNone(run.call_args.kwargs["extra_participants"])

    def test_high_risk_widens_with_caller_and_three_rounds(self):
        task = board.create_task(title=HARD_TITLE, workspace=self.slug, agent="opencode")
        with mock.patch.object(autotrigger.debate_loop, "run_for_task",
                               return_value={"status": "DEBATED"}) as run:
            autotrigger.run_council(task["id"], self.slug, "qoder", "high")
        self.assertEqual(run.call_args.kwargs["rounds"], 3)
        self.assertEqual(run.call_args.kwargs["extra_participants"], ["qoder"])


class TestEnsureAuthority(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase4")
        _write_topology(self.slug, ALLOWING_YAML)   # qoder -> opencode | agy
        self.task = board.create_task(title=HARD_TITLE, workspace=self.slug,
                                      agent="opencode")

    def _authorize(self, elected=None):
        return _authorize(self.slug, self.task["id"], elected)

    def _deny_static_route(self):
        _write_topology(self.slug)                  # qoder has no edges

    def test_runs_the_council_when_no_decision_exists(self):
        decision = {"decision_id": "dec_x", "task_id": self.task["id"],
                    "status": "AUTHORIZED",
                    "elected_roles": {"qoder": "orchestrator", "opencode": "builder"}}
        with mock.patch.object(autotrigger, "run_council",
                               return_value={"status": "DEBATED"}) as run, \
             mock.patch.object(autotrigger.deliberation, "adjudicate",
                               return_value={"ok": True, "status": "AUTHORIZED",
                                             "decision": decision}):
            res = autotrigger.ensure_authority(self.task["id"], self.slug,
                                               "qoder", "opencode")
        self.assertTrue(res["ok"], res)
        run.assert_called_once()
        self.assertEqual(res["target"], "opencode")
        self.assertEqual(res["path"], "static")

    def test_blocked_debate_is_an_honest_refusal(self):
        with mock.patch.object(autotrigger, "run_council",
                               return_value={"status": "BLOCKED",
                                             "reason": "too few live available seats (need at least 2)"}):
            res = autotrigger.ensure_authority(self.task["id"], self.slug, "qoder", "opencode")
        self.assertFalse(res["ok"])
        self.assertTrue(res["blocked"])
        self.assertIn("too few live available seats", res["detail"])

    def test_blocked_adjudication_is_an_honest_refusal(self):
        with mock.patch.object(autotrigger, "run_council",
                               return_value={"status": "DEBATED"}), \
             mock.patch.object(autotrigger.deliberation, "adjudicate",
                               return_value={"ok": False, "status": "BLOCKED",
                                             "reason": "required participants did not contribute: agy"}):
            res = autotrigger.ensure_authority(self.task["id"], self.slug, "qoder", "opencode")
        self.assertFalse(res["ok"])
        self.assertIn("required participants did not contribute", res["detail"])

    def test_existing_authorized_decision_is_reused(self):
        self._authorize()
        with mock.patch.object(autotrigger, "run_council",
                               side_effect=AssertionError("must not debate twice")), \
             mock.patch.object(autotrigger.deliberation, "adjudicate",
                               side_effect=AssertionError("must not adjudicate twice")):
            res = autotrigger.ensure_authority(self.task["id"], self.slug, "qoder", "opencode")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["target"], "opencode")
        self.assertEqual(res["path"], "static")

    def test_mints_a_mandate_when_the_signed_edge_denies(self):
        self._deny_static_route()
        self._authorize()
        with mock.patch.object(autotrigger, "run_council",
                               side_effect=AssertionError("decision already exists")):
            res = autotrigger.ensure_authority(self.task["id"], self.slug, "qoder", "opencode")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["path"], "mandate-minted")
        self.assertEqual(res["role"], "orchestrator")
        ok, why = grants.check_mandate("qoder", "qoder", "opencode", self.task["id"],
                                       "orchestrator", self.slug)
        self.assertTrue(ok, why)

    def test_reuses_a_live_mandate(self):
        self._deny_static_route()
        self._authorize()
        autotrigger.ensure_authority(self.task["id"], self.slug, "qoder", "opencode")
        with mock.patch.object(autotrigger.grants, "mint_council_mandate",
                               side_effect=AssertionError("must reuse the live mandate")):
            res = autotrigger.ensure_authority(self.task["id"], self.slug, "qoder", "opencode")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["path"], "mandate-reused")

    def test_re_mints_only_after_the_mandate_was_spent(self):
        self._deny_static_route()
        self._authorize()
        autotrigger.ensure_authority(self.task["id"], self.slug, "qoder", "opencode")
        grants.consume_mandate("qoder", "qoder", "opencode", self.task["id"],
                               "orchestrator", self.slug)
        res = autotrigger.ensure_authority(self.task["id"], self.slug, "qoder", "opencode")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["path"], "mandate-minted")

    def test_absent_policy_refuses_with_a_reason(self):
        _write_topology(self.slug, SEATS_YAML.split("council_grants:")[0])
        self._authorize()
        res = autotrigger.ensure_authority(self.task["id"], self.slug, "qoder", "opencode")
        self.assertFalse(res["ok"])
        self.assertIn("no council_grants policy", res["detail"])

    def test_caller_without_an_elected_role_is_refused(self):
        self._deny_static_route()
        self._authorize(elected={"opencode": "builder", "agy": "reviewer"})
        res = autotrigger.ensure_authority(self.task["id"], self.slug, "qoder", "opencode")
        self.assertFalse(res["ok"])
        self.assertIn("holds no elected role", res["detail"])

    def test_static_edge_needs_no_policy(self):
        _write_topology(self.slug, ALLOWING_YAML.split("council_grants:")[0])
        self._authorize()
        res = autotrigger.ensure_authority(self.task["id"], self.slug, "qoder", "opencode")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["path"], "static")

    def test_elected_builder_overrides_the_card_default(self):
        self._deny_static_route()
        self._authorize(elected={"qoder": "orchestrator", "agy": "builder",
                                 "opencode": "reviewer"})
        res = autotrigger.ensure_authority(self.task["id"], self.slug, "qoder", "opencode")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["target"], "agy")


class TestDispatchTrigger(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase4")
        _write_topology(self.slug, ALLOWING_YAML)
        old = os.environ.get("BRAIN_AGENT")
        os.environ["BRAIN_AGENT"] = "qoder"
        self.addCleanup(lambda: os.environ.pop("BRAIN_AGENT", None) if old is None
                        else os.environ.__setitem__("BRAIN_AGENT", old))

    def _argv(self):
        return [sys.executable, "-c", "print('child ran')"]

    def _card(self, title=HARD_TITLE, status=""):
        return board.create_task(title=title, workspace=self.slug,
                                 agent="opencode", status=status)

    def test_blocked_council_returns_blocked_and_opens_no_session(self):
        task = self._card()
        with mock.patch.object(autotrigger, "run_council",
                               return_value={"status": "BLOCKED",
                                             "reason": "too few live available seats (need at least 2)"}):
            res = dispatch.dispatch(task["id"], agent="opencode", workspace=self.slug, wait=True)
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("blocked"))
        active = [s for s in coordination.list_sessions(workspace=self.slug, active_only=True)
                  if str(s["fm"].get("task_id")) == task["id"]]
        self.assertEqual(active, [])

    def test_blocked_council_never_falls_back_to_a_direct_dispatch(self):
        task = self._card()
        with mock.patch.object(autotrigger, "run_council",
                               return_value={"status": "BLOCKED", "reason": "no live seats"}), \
             mock.patch.object(dispatch.subprocess, "Popen",
                               side_effect=AssertionError("no child may launch")):
            res = dispatch.dispatch(task["id"], agent="opencode", workspace=self.slug, wait=True)
        self.assertFalse(res["ok"])

    def test_easy_card_opens_no_room(self):
        task = self._card(title=EASY_TITLE)
        with mock.patch.object(dispatch, "cli_argv", return_value=self._argv()):
            res = dispatch.dispatch(task["id"], agent="opencode", workspace=self.slug, wait=True)
        self.assertTrue(res["ok"], res)
        self.assertFalse(deliberation.has_room(task["id"], self.slug))

    def test_review_card_is_never_debated_or_redirected(self):
        task = self._card(status="review")          # hard title, already in review
        with mock.patch.object(autotrigger, "ensure_authority",
                               side_effect=AssertionError("review must not debate")), \
             mock.patch.object(dispatch, "cli_argv", return_value=self._argv()):
            res = dispatch.dispatch(task["id"], agent="agy", workspace=self.slug, wait=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["agent"], "agy")

    def test_hard_card_dispatches_the_mandate_route_and_burns_it_once(self):
        _write_topology(self.slug)                  # qoder has no edges
        task = self._card()
        # Phase 3 precedent: the setup move runs unseated, then the caller is
        # seated for the dispatch itself.
        old = os.environ.pop("BRAIN_AGENT", None)
        try:
            _authorize(self.slug, task["id"])
        finally:
            os.environ["BRAIN_AGENT"] = old or "qoder"
        with mock.patch.object(dispatch, "cli_argv", return_value=self._argv()):
            res = dispatch.dispatch(task["id"], agent="opencode", workspace=self.slug, wait=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(grants.list_mandates(self.slug), [])
        used = list((grants.grants_dir() / "used").glob("mandate_*.json"))
        self.assertEqual(len(used), 1)


class TestEndToEndCouncilDispatch(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase4")
        _write_topology(self.slug)                  # qoder has no edge -> mandate path
        old = os.environ.get("BRAIN_AGENT")
        os.environ["BRAIN_AGENT"] = "qoder"
        self.addCleanup(lambda: os.environ.pop("BRAIN_AGENT", None) if old is None
                        else os.environ.__setitem__("BRAIN_AGENT", old))

    def test_hard_card_debates_elects_and_dispatches_the_elected_builder(self):
        task = board.create_task(title=HARD_TITLE, workspace=self.slug, agent="opencode")
        seats = [_seat("qoder", "orchestrator"), _seat("opencode", "builder"),
                 _seat("agy", "reviewer")]
        with mock.patch.object(debate_loop, "probe_all", return_value=seats), \
             mock.patch.object(debate_loop, "busy_agents", return_value=set()), \
             mock.patch.object(debate_loop, "take_turn", return_value="ok"), \
             mock.patch.object(debate_loop, "self_select",
                               side_effect=["orchestrator", "builder", "reviewer"] * 3), \
             mock.patch.object(dispatch, "cli_argv",
                               return_value=[sys.executable, "-c", "print('child ran')"]):
            res = dispatch.dispatch(task["id"], agent="opencode", workspace=self.slug, wait=True)

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["agent"], "opencode")
        decision = deliberation.decision_for_task(task["id"], self.slug)
        self.assertEqual(decision["status"], "AUTHORIZED")
        self.assertEqual(decision["elected_roles"]["opencode"], "builder")
        self.assertEqual(grants.list_mandates(self.slug), [])
        self.assertEqual(len(list((grants.grants_dir() / "used").glob("mandate_*.json"))), 1)
