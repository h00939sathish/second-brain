# -*- coding: utf-8 -*-
"""Phase 3: council-mandate authority (attested decision -> scoped route -> burn)."""

import hashlib
import json
import os
import sys
import unittest
from unittest import mock

import tests.harness as h  # noqa: F401  (must import first: redirects the vault)
from brain import (attest, board, const, deliberation, dispatch, grants, paths,
                   topology, workspaces as ws_mod)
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

    def test_policy_is_pinned_checks_hash_and_signature(self):
        topo = _write_topology(self.slug)
        digest = hashlib.sha256(topo.read_bytes()).hexdigest()
        pin = topo.parent / "topology.pin.json"
        pin.write_text(json.dumps(attest.sign({"kind": "topology-pin",
                                               "sha256": digest})), encoding="utf-8")
        ok, why = topology.policy_is_pinned(paths.VAULT, self.slug)
        self.assertTrue(ok, why)
        topo.write_text(topo.read_text(encoding="utf-8") + "\n# edited\n",
                        encoding="utf-8")
        ok, why = topology.policy_is_pinned(paths.VAULT, self.slug)
        self.assertFalse(ok)
        self.assertIn("edited after", why)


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


class TestMandateMint(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase3")
        _write_topology(self.slug)
        self.tid, self.decision = _authorized_decision(self.slug)

    def _mint(self, seat="qoder", role="orchestrator", source="qoder", target="agy",
              ttl=600):
        return grants.mint_council_mandate(self.decision["decision_id"], seat, role,
                                           source, target, ttl_seconds=ttl,
                                           workspace=self.slug)

    def test_mint_succeeds_for_an_elected_seat(self):
        ok, rec = self._mint()
        self.assertTrue(ok, rec)
        self.assertEqual(rec["kind"], "council-mandate")
        self.assertEqual(rec["task_id"], self.tid)
        self.assertEqual(rec["route"], {"from": "qoder", "to": "agy"})
        self.assertEqual(rec["decision_id"], self.decision["decision_id"])
        self.assertEqual(attest.VERIFIED, attest.verify(rec))

    def test_mint_refuses_unelected_seat_role_pair(self):
        ok, why = self._mint(seat="agy", role="builder")
        self.assertFalse(ok)
        self.assertIn("did not elect", why)

    def test_mint_refuses_role_outside_policy(self):
        _write_topology(self.slug, SEATS_YAML.replace(
            "[orchestrator, builder, reviewer]", "[orchestrator, builder]"))
        ok, why = self._mint(seat="agy", role="reviewer")
        self.assertFalse(ok)
        self.assertIn("policy does not allow", why)

    def test_mint_refuses_ttl_over_policy_max(self):
        ok, why = self._mint(ttl=901)
        self.assertFalse(ok)
        self.assertIn("exceeds policy maximum", why)

    def test_mint_refuses_after_count_bound(self):
        self.assertTrue(self._mint(target="agy")[0])
        self.assertTrue(self._mint(target="opencode")[0])
        ok, why = self._mint(target="agy", role="reviewer", seat="qoder")
        self.assertFalse(ok)
        self.assertIn("maximum for mandates per decision", why)

    def test_mint_refuses_tampered_decision(self):
        path = deliberation.room_dir(self.tid, self.slug) / "decision.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("attestation", None)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        ok, why = self._mint()
        self.assertFalse(ok)
        self.assertIn("not witness-attested", why)

    def test_mint_refuses_without_policy(self):
        _write_topology(self.slug, SEATS_YAML.split("council_grants:")[0])
        ok, why = self._mint()
        self.assertFalse(ok)
        self.assertIn("no council_grants policy", why)

    def test_mint_requires_operator_pin_under_installed_trust(self):
        with mock.patch.object(attest, "installed", return_value=True):
            ok, why = self._mint()
        self.assertFalse(ok)
        self.assertIn("not operator-pinned", why)


class TestMandateCheck(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase3")
        _write_topology(self.slug)
        self.tid, self.decision = _authorized_decision(self.slug)
        ok, self.rec = grants.mint_council_mandate(
            self.decision["decision_id"], "qoder", "orchestrator", "qoder", "agy",
            ttl_seconds=600, workspace=self.slug)
        self.assertTrue(ok, self.rec)

    def test_check_accepts_the_exact_tuple(self):
        ok, why = grants.check_mandate("qoder", "qoder", "agy", self.tid,
                                       "orchestrator", self.slug)
        self.assertTrue(ok, why)
        self.assertIn(self.decision["decision_id"], why)

    def test_check_denies_any_mismatch(self):
        self.assertFalse(grants.check_mandate("qoder", "qoder", "opencode", self.tid,
                                              "orchestrator", self.slug)[0])
        self.assertFalse(grants.check_mandate("qoder", "qoder", "agy", self.tid,
                                              "builder", self.slug)[0])
        self.assertFalse(grants.check_mandate("qoder", "qoder", "agy", "t-other",
                                              "orchestrator", self.slug)[0])
        self.assertFalse(grants.check_mandate("qoder", "qoder", "agy", self.tid,
                                              "orchestrator", "other-ws")[0])

    def test_expired_mandate_is_denied(self):
        past = grants._plus(grants._stamp(), -60)
        rec = dict(self.rec)
        rec.pop("attestation", None)
        rec["expires"] = past
        signed = attest.sign(rec)
        path = grants.grants_dir() / f"{rec['grant_id']}.json"
        path.write_text(json.dumps(signed, indent=2), encoding="utf-8")
        ok, why = grants.check_mandate("qoder", "qoder", "agy", self.tid,
                                       "orchestrator", self.slug)
        self.assertFalse(ok)
        self.assertIn("expired", why)


class TestCanRouteMandate(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase3")
        _write_topology(self.slug)
        self.tid, self.decision = _authorized_decision(self.slug)

    def _mint(self, target="agy"):
        ok, rec = grants.mint_council_mandate(
            self.decision["decision_id"], "qoder", "orchestrator", "qoder", target,
            ttl_seconds=600, workspace=self.slug)
        self.assertTrue(ok, rec)
        return rec

    def test_undeclared_edge_denied_without_mandate(self):
        ok, why = topology.can_route("qoder", "agy", self.slug,
                                     task_id=self.tid, role="orchestrator")
        self.assertFalse(ok)
        self.assertIn("no routing edge", why)

    def test_live_mandate_authorizes_and_is_not_spent(self):
        self._mint()
        ok, why = topology.can_route("qoder", "agy", self.slug,
                                     task_id=self.tid, role="orchestrator")
        self.assertTrue(ok, why)
        self.assertTrue(why.startswith("council-mandate:"), why)
        ok, why = topology.can_route("qoder", "agy", self.slug,
                                     task_id=self.tid, role="orchestrator")
        self.assertTrue(ok, "a check must not burn the mandate")

    def test_signed_edge_wins_and_ignores_mandates(self):
        ok, why = topology.can_route("qoder", "opencode", self.slug,
                                     task_id=self.tid, role="orchestrator")
        self.assertTrue(ok, why)
        self.assertTrue(why.startswith("edge:"), why)

    def test_no_task_id_means_no_mandate_lookup(self):
        self._mint()
        ok, _ = topology.can_route("qoder", "agy", self.slug)
        self.assertFalse(ok)

    def test_burned_mandate_no_longer_authorizes(self):
        self._mint()
        ok, why = grants.consume_mandate("qoder", "qoder", "agy", self.tid,
                                         "orchestrator", self.slug)
        self.assertTrue(ok, why)
        ok, why = topology.can_route("qoder", "agy", self.slug,
                                     task_id=self.tid, role="orchestrator")
        self.assertFalse(ok)


class TestDispatchBurn(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase3")
        _write_topology(self.slug)
        self.tid, self.decision = _authorized_decision(self.slug)
        old = os.environ.get("BRAIN_AGENT")
        os.environ["BRAIN_AGENT"] = "qoder"
        self.addCleanup(lambda: os.environ.pop("BRAIN_AGENT", None) if old is None
                        else os.environ.__setitem__("BRAIN_AGENT", old))

    def _argv(self):
        return [sys.executable, "-c", "print('child ran')"]

    def test_dispatch_burns_mandate_once(self):
        ok, rec = grants.mint_council_mandate(
            self.decision["decision_id"], "qoder", "orchestrator", "qoder", "agy",
            ttl_seconds=600, workspace=self.slug)
        self.assertTrue(ok, rec)
        with mock.patch.object(dispatch, "cli_argv", return_value=self._argv()):
            res = dispatch.dispatch(self.tid, agent="agy", workspace=self.slug, wait=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(grants.list_mandates(self.slug), [])
        used = list((grants.grants_dir() / "used").glob("mandate_*.json"))
        self.assertEqual(len(used), 1)
        with mock.patch.object(dispatch, "cli_argv", return_value=self._argv()):
            with self.assertRaises(topology.TopologyError):
                dispatch.dispatch(self.tid, agent="agy", workspace=self.slug, wait=True)

    def test_signed_edge_dispatch_spends_nothing(self):
        with mock.patch.object(dispatch, "cli_argv", return_value=self._argv()):
            res = dispatch.dispatch(self.tid, agent="opencode", workspace=self.slug, wait=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(grants.list_mandates(self.slug), [])
        self.assertEqual(list((grants.grants_dir() / "used").glob("mandate_*.json")), [])

    def test_dispatch_refuses_when_burn_fails(self):
        ok, rec = grants.mint_council_mandate(
            self.decision["decision_id"], "qoder", "orchestrator", "qoder", "agy",
            ttl_seconds=600, workspace=self.slug)
        self.assertTrue(ok, rec)
        with mock.patch.object(grants, "consume_mandate",
                               return_value=(False, "cannot retire the mandate file")):
            with mock.patch.object(dispatch, "cli_argv", return_value=self._argv()):
                res = dispatch.dispatch(self.tid, agent="agy", workspace=self.slug, wait=True)
        self.assertFalse(res["ok"])
        self.assertIn("could not be burned", res["detail"])


class TestMandateCli(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase3")
        _write_topology(self.slug)
        self.tid, self.decision = _authorized_decision(self.slug)

    def test_mint_then_list(self):
        code, stdout, stderr = h.run(
            "mandate", "mint", "--decision", self.decision["decision_id"],
            "--seat", "qoder", "--role", "orchestrator", "--to", "agy",
            "-w", self.slug)
        self.assertEqual(code, 0, stderr)
        self.assertIn("mandate_", stdout)
        code, stdout, _ = h.run("mandate", "list", "-w", self.slug)
        self.assertEqual(code, 0)
        self.assertIn("qoder", stdout)
        self.assertIn("agy", stdout)
