# Dynamic Roles Phase 3 — Council-Mandate Authority Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn an AUTHORIZED, witness-attested deliberation decision into scoped, single-use routing authority that `topology.can_route` accepts and `dispatch` burns exactly once.

**Architecture:** The operator pre-approves a `council_grants` policy block in `topology.yaml` (allowed roles, max TTL, max mandates per decision). `deliberation.adjudicate` seals its AUTHORIZED `decision.json` with an attestation (in-process sign in bootstrap, witness `attest-decision` verb under installed trust). `grants.py` gains a second record kind, `council-mandate`, bound to `(seat, role, task_id, route, workspace, decision_id)` and minted only from an attested decision under the policy bounds. `can_route` gains a mandate branch after static edges (never overriding a signed edge), validating without spending; `dispatch` burns the mandate immediately before launching the child, refusing to launch if the burn fails. Bootstrap signing is honest-but-forgeable by definition; the chain becomes non-forgeable when trust is installed, because only the witness can sign.

**Tech Stack:** Python 3.14 (`C:/Python314/python.exe`), stdlib only (json, datetime, os, hashlib, yaml already a dependency), unittest via pytest, Windows named pipes for the witness verbs.

**Spec:** `docs/superpowers/specs/2026-11-15-dynamic-roles-debate-layer-design.md` (Phase 3 section)

## Global Constraints

- Run everything from the vault root `D:\projects\second-brain`; tests: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/ -q`.
- Never skip, delete, weaken, or xfail a test to get green. New skips are forbidden; the two Windows-only tests in Task 4 are guarded by `skipUnless(sys.platform == "win32")`, which is a platform precondition, not a weak test.
- Baseline before this phase: 551 passed, 1 skipped, 1 xfailed (2026-11-15). After this phase every pre-existing test must still pass.
- Never use `--force`, `BRAIN_BYPASS=1`, or edits to `topology.pin.json` anywhere in this work.
- Do not push. Do not touch `C:\Users\h0093\.claude\settings.json`, `C:\Users\h0093\.codex\config.toml`, or `C:\Users\h0093\.qoder\settings.json`.
- **Do not edit `workspaces/second-brain/meta/topology.yaml`.** The live `council_grants` block is operator-owned and lands only after explicit operator approval (see "Operator step" at the end). Tests write their own topology files inside the throwaway test vault.
- Report only numbers you actually ran; paste failing output at red steps.
- Threat-model note: witness attestation makes a decision tamper-evident *after* sealing and makes minting depend on a witness-signed record. It does not re-run the deliberation gates; that remains the control plane's job (same trust model as the rest of the vault). Do not claim more in commit messages.

---

### Task 1: `council_grants` policy schema and accessor (topology.py)

**Files:**
- Modify: `brain/topology.py` (constants near line 41, `_validate` at line 105, new accessor after `load`)
- Create: `tests/test_council_mandates.py`

**Interfaces:**
- Consumes: `const.ROLES` from `brain/const.py:69`.
- Produces: `topology.COUNCIL_GRANTS_KEY = "council_grants"`; `topology.council_policy(workspace="") -> dict | None` (validated policy or None); `topology._validate_council_grants(policy)` raising `TopologyError` on a malformed block, called from `_validate`; `topology.policy_is_pinned(vault_root, workspace) -> tuple[bool, str]` (attest-verified pin whose sha256 matches topology.yaml; usable by the witness process, which must not rely on `paths.VAULT`).

- [ ] **Step 1: Write the failing tests**

Create `tests/test_council_mandates.py` with exactly:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `C:/Python314/python.exe -m pytest tests/test_council_mandates.py -q`
Expected: `AttributeError: module 'brain.topology' has no attribute 'council_policy'` (and the TopologyError assertions fail because the block is never validated).

- [ ] **Step 3: Implement the policy schema**

In `brain/topology.py`, after `ROUTING_EDGES` (line 41), add:

```python
COUNCIL_GRANTS_KEY = "council_grants"
```

In `_validate`, after the edge loop and before `_detect_cycle(seats)`, add:

```python
    policy = data.get(COUNCIL_GRANTS_KEY)
    if policy is not None:
        _validate_council_grants(policy)
```

Add these functions after `load` (before `_validate`):

```python
def _validate_council_grants(policy):
    """Validate the operator-approved council-mandate policy block."""
    if not isinstance(policy, dict):
        raise TopologyError("council_grants must be a mapping")
    allowed = policy.get("allowed_roles")
    if not isinstance(allowed, list) or not allowed:
        raise TopologyError("council_grants.allowed_roles must be a non-empty list")
    unknown = [r for r in allowed if r not in const.ROLES]
    if unknown:
        raise TopologyError(
            f"council_grants.allowed_roles has unknown roles: {', '.join(map(str, unknown))}"
        )
    for key in ("max_ttl_seconds", "max_mandates_per_decision"):
        value = policy.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise TopologyError(f"council_grants.{key} must be a positive integer")


def council_policy(workspace: str = "") -> dict | None:
    """The validated council-mandate policy for this workspace, or None."""
    topo = load(workspace)
    if topo is None:
        return None
    policy = topo.get(COUNCIL_GRANTS_KEY)
    return policy if isinstance(policy, dict) else None


def policy_is_pinned(vault_root: Path, workspace: str) -> tuple:
    """Is the policy block the operator approved? Pure path-based, no globals.

    The witness process holds a `vault` argument, not this module's VAULT, so the
    check must be expressible against an explicit root.
    """
    from . import attest

    meta = Path(vault_root) / "workspaces" / workspace / const.META_DIR
    topo_path = meta / TOPOLOGY_FILE
    pin_path_ = meta / PIN_FILE
    if not topo_path.exists():
        return False, "no topology.yaml"
    if not pin_path_.exists():
        return False, "no signed pin"
    try:
        record = json.loads(pin_path_.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, "pin is unreadable"
    if attest.verify(record) != attest.VERIFIED:
        return False, "pin failed attestation"
    digest = hashlib.sha256(topo_path.read_bytes()).hexdigest()
    if str(record.get("sha256") or "") != digest:
        return False, "topology.yaml was edited after it was pinned"
    return True, f"sha256={digest[:12]}…"
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `C:/Python314/python.exe -m pytest tests/test_council_mandates.py -q`
Expected: 5 passed.

- [ ] **Step 5: Run the neighbouring suites**

Run: `C:/Python314/python.exe -m pytest tests/test_dispatch_route.py tests/test_debate_election.py -q`
Expected: all pass (the new key is optional; existing topologies without it are unaffected).

- [ ] **Step 6: Commit**

```bash
git add brain/topology.py tests/test_council_mandates.py
git commit -m "feat(topology): validate operator council_grants policy block"
```

---

### Task 2: Decision attestation anchor (deliberation.py)

**Files:**
- Modify: `brain/deliberation.py` (imports at top, new helpers after `has_room`, `adjudicate` decision write at ~line 445)
- Modify: `tests/test_council_mandates.py` (append class)

**Interfaces:**
- Consumes: `attest.sign/verify/installed` (`brain/attest.py`), `witness.transact` (`brain/witness.py:31`), `events.emit`.
- Produces: `deliberation.load_decision(decision_id, workspace="") -> dict | None`; `deliberation.elected_role(task_id, seat, workspace="") -> str`; `deliberation._seal_decision(decision, slug, task_id, rdir) -> tuple[dict, bool]`; `adjudicate` now returns `decision` with an `attestation` field (bootstrap) and `"attested": bool` in its result.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_council_mandates.py`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `C:/Python314/python.exe -m pytest tests/test_council_mandates.py -q -k "Attestation or elected_role"`
Expected: fails with `AttributeError: module 'brain.deliberation' has no attribute 'load_decision'` and `'attestation' not in decision`.

- [ ] **Step 3: Implement the anchor**

In `brain/deliberation.py`, add `import os` to the stdlib imports (line 14 area, before `from pathlib import Path`).

After `has_room` (line 37), add:

```python
def load_decision(decision_id: str, workspace: str = "") -> Optional[dict]:
    """The decision record with this id, wherever its room lives."""
    slug = workspace or ws_mod.default_workspace()
    root = deliberation_dir(slug)
    for room in sorted(root.iterdir()):
        path = room / "decision.json"
        if not room.is_dir() or not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if str(data.get("decision_id") or "") == decision_id:
            return data
    return None


def elected_role(task_id: str, seat: str, workspace: str = "") -> str:
    """The execution role this seat was elected to for this task, or ''."""
    slug = workspace or ws_mod.default_workspace()
    if not seat or not has_room(task_id, slug):
        return ""
    ctx = get_room(task_id, slug)["context"]
    return str((ctx.get("elected_roles") or {}).get(seat) or "")


def _seal_decision(decision: dict, slug: str, task_id: str,
                   rdir: Path) -> tuple:
    """Attest an AUTHORIZED decision so the mandate chain has a signed root."""
    from . import attest

    signed, attested = decision, False
    try:
        if attest.installed() and os.name == "nt":
            from . import witness
            resp = witness.transact({
                "action": "attest-decision", "workspace": slug,
                "task_id": task_id, "decision_id": decision["decision_id"],
            })
            if resp.get("status") == "ok" and isinstance(resp.get("decision"), dict):
                signed, attested = resp["decision"], True
        else:
            signed, attested = attest.sign(decision), True
    except Exception:
        signed, attested = decision, False
    (rdir / "decision.json").write_text(json.dumps(signed, indent=2), encoding="utf-8")
    return signed, attested
```

In `adjudicate`, replace:

```python
    rdir = room_dir(task_id, slug)
    (rdir / "decision.json").write_text(json.dumps(decision, indent=2), encoding="utf-8")
```

with:

```python
    rdir = room_dir(task_id, slug)
    decision, attested = _seal_decision(decision, slug, task_id, rdir)
    if not attested:
        events.emit("DECISION_ATTESTATION_FAILED", stage="AUTHORIZE", actor=actor,
                    workspace=slug, task_id=task_id,
                    payload={"decision_id": decision_id})
```

And in the success return, add `"attested": attested` beside `"status": "AUTHORIZED"`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `C:/Python314/python.exe -m pytest tests/test_council_mandates.py tests/test_debate_election.py -q`
Expected: all pass (9 new+old mandate tests, 8 election tests).

- [ ] **Step 5: Commit**

```bash
git add brain/deliberation.py tests/test_council_mandates.py
git commit -m "feat(deliberation): attest AUTHORIZED decisions at adjudication"
```

---

### Task 3: Council-mandate records in grants.py

**Files:**
- Modify: `brain/grants.py` (imports, new constants/helpers after `list_grants`)
- Modify: `tests/test_council_mandates.py` (append classes)

**Interfaces:**
- Consumes: `deliberation.load_decision` (Task 2), `topology.council_policy` (Task 1), `attest.verify/sign`, `const.ROLES`, existing `_retire`, `_emit`, `grants_dir()`, `_used_dir()`, `_expired`.
- Produces: `grants.MANDATE_KIND = "council-mandate"`; `grants.mandate_count(decision_id) -> int`; `grants.find_mandate(seat, source, target, task_id, role, workspace) -> (record|None, path|None)`; `grants.check_mandate(...) -> tuple[bool, str]` (no burn); `grants.consume_mandate(...) -> tuple[bool, str]` (burns); `grants.mint_council_mandate(decision_id, seat, role, source, target, ttl_seconds=600, workspace="") -> tuple[bool, dict|str]`; `grants.validate_mandate_mint(decision, seat, role, source, target, ttl_seconds, policy, existing_count) -> tuple[bool, str]` (pure, reused by the witness); `grants.list_mandates(workspace="") -> list`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_council_mandates.py`:

```python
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
        ok, why = self._mint(target="opencode")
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `C:/Python314/python.exe -m pytest tests/test_council_mandates.py -q -k "Mandate"`
Expected: `AttributeError: module 'brain.grants' has no attribute 'mint_council_mandate'`.

- [ ] **Step 3: Implement the mandate machinery**

In `brain/grants.py`, change the datetime import line to:

```python
from datetime import datetime, timedelta, timezone
```

After `GRANT_KIND = "bypass-grant"` add:

```python
MANDATE_KIND = "council-mandate"
```

After `list_grants()` add:

```python
def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plus(stamp: str, seconds: int) -> str:
    when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (when + timedelta(seconds=int(seconds))).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mandate_records(include_used: bool = False) -> list:
    paths = sorted(grants_dir().glob("mandate_*.json"))
    if include_used:
        paths += sorted(_used_dir().glob("mandate_*.json"))
    out = []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if str(data.get("kind") or "") == MANDATE_KIND:
            out.append((data, path))
    return out


def mandate_count(decision_id: str) -> int:
    """Every mandate ever minted for this decision, burned or not."""
    return sum(1 for rec, _ in _mandate_records(include_used=True)
               if str(rec.get("decision_id") or "") == decision_id)


def find_mandate(seat: str, source: str, target: str, task_id: str, role: str,
                 workspace: str) -> tuple:
    for rec, path in _mandate_records():
        route = rec.get("route") or {}
        if (str(rec.get("seat") or "") == seat
                and str(rec.get("task_id") or "") == task_id
                and str(rec.get("role") or "") == role
                and str(rec.get("workspace") or "") == workspace
                and str(route.get("from") or "") == source
                and str(route.get("to") or "") == target):
            return rec, path
    return None, None


def check_mandate(seat: str, source: str, target: str, task_id: str, role: str,
                  workspace: str) -> tuple:
    """Is there a live, attested mandate for this exact tuple? Spends nothing."""
    if not (seat and source and target and task_id and role and workspace):
        return False, "council-mandate needs seat, route, task, role and workspace named"
    rec, _ = find_mandate(seat, source, target, task_id, role, workspace)
    if not rec:
        return False, "no live council-mandate for this exact (seat, role, task, route)"
    state = attest.verify(rec)
    if state != attest.VERIFIED:
        return False, f"council-mandate signature is {state}"
    if _expired(rec):
        return False, f"council-mandate expired at {rec.get('expires')}"
    return True, (f"decision {rec.get('decision_id')} elected {seat} as {role} "
                  f"for {task_id} on {source}->{target}")


def consume_mandate(seat: str, source: str, target: str, task_id: str, role: str,
                    workspace: str) -> tuple:
    """Burn a mandate. One route, then it is gone whatever it bought."""
    ok, why = check_mandate(seat, source, target, task_id, role, workspace)
    if not ok:
        return False, why
    rec, path = find_mandate(seat, source, target, task_id, role, workspace)
    if not rec:
        return False, "council-mandate disappeared between check and spend"
    spent, err = _retire(rec, path)
    if not spent:
        return False, err
    _emit("MANDATE_BURNED", seat, f"route:{source}->{target}", workspace, why,
          {"decision_id": rec.get("decision_id"), "task_id": task_id})
    return True, why


def validate_mandate_mint(decision: dict, seat: str, role: str, source: str,
                          target: str, ttl_seconds: int, policy: dict,
                          existing_count: int) -> tuple:
    """Pure gate: everything a mint needs to be true. Also run by the witness."""
    if not isinstance(decision, dict) or decision.get("status") != "AUTHORIZED":
        return False, "decision is not AUTHORIZED"
    if attest.verify(decision) != attest.VERIFIED:
        return False, "decision is not witness-attested"
    if str((decision.get("elected_roles") or {}).get(seat) or "") != role:
        return False, f"decision did not elect {seat!r} as {role!r}"
    if role not in const.ROLES:
        return False, f"unknown role {role!r}"
    if not policy:
        return False, "no council_grants policy declared in topology.yaml"
    if role not in (policy.get("allowed_roles") or []):
        return False, f"policy does not allow role {role!r}"
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
        return False, "ttl_seconds must be a positive integer"
    if ttl_seconds > int(policy.get("max_ttl_seconds") or 0):
        return False, (f"ttl {ttl_seconds}s exceeds policy maximum "
                       f"{policy.get('max_ttl_seconds')}s")
    if existing_count >= int(policy.get("max_mandates_per_decision") or 0):
        return False, "policy maximum for mandates per decision reached"
    if not (seat and source and target):
        return False, "seat, source and target are required"
    return True, ""


def mint_council_mandate(decision_id: str, seat: str, role: str, source: str,
                         target: str, ttl_seconds: int = 600,
                         workspace: str = "") -> tuple:
    """Mint one scoped, single-use mandate from an attested AUTHORIZED decision."""
    from . import deliberation, topology, workspaces as ws_mod
    from .errors import TopologyError

    slug = workspace or ws_mod.default_workspace()
    if attest.installed():
        pinned, detail = topology.policy_is_pinned(VAULT, slug)
        if not pinned:
            return False, f"council_grants policy is not operator-pinned: {detail}"
    decision = deliberation.load_decision(decision_id, slug)
    if not decision:
        return False, f"no decision {decision_id} on record"
    try:
        policy = topology.council_policy(slug)
    except TopologyError as exc:
        return False, str(exc)
    ok, why = validate_mandate_mint(decision, seat, role, source, target,
                                    ttl_seconds, policy, mandate_count(decision_id))
    if not ok:
        return False, why
    if attest.installed() and not attest.signer_identity_ok():
        from . import witness
        try:
            resp = witness.transact({
                "action": "mint-council-mandate", "workspace": slug,
                "decision_id": decision_id, "seat": seat, "role": role,
                "source": source, "target": target,
                "ttl_seconds": int(ttl_seconds),
            })
        except Exception as exc:
            return False, f"witness unreachable: {exc}"
        if resp.get("status") != "ok" or not isinstance(resp.get("mandate"), dict):
            return False, str(resp.get("error") or "witness refused the mint")
        return True, resp["mandate"]

    task_id = str(decision.get("task_id") or "")
    if not task_id:
        return False, "decision does not name a task"
    nonce = os.urandom(16).hex()
    stamp = _stamp()
    record = {
        "kind": MANDATE_KIND,
        "grant_id": f"mandate_{nonce[:12]}",
        "nonce": nonce,
        "decision_id": decision_id,
        "task_id": task_id,
        "seat": seat,
        "role": role,
        "route": {"from": source, "to": target},
        "workspace": slug,
        "issued": stamp,
        "expires": _plus(stamp, ttl_seconds),
        "single_use": True,
        "minted_by": attest.mode(),
    }
    try:
        signed = attest.sign(record)
    except Exception as exc:
        return False, f"signing failed: {exc}"
    grants_dir().mkdir(parents=True, exist_ok=True)
    path = grants_dir() / f"{record['grant_id']}.json"
    path.write_text(json.dumps(signed, indent=2), encoding="utf-8")
    _emit("MANDATE_MINTED", seat, f"route:{source}->{target}", slug,
          f"decision {decision_id}: {seat} as {role} on {source}->{target}",
          {"decision_id": decision_id, "task_id": task_id,
           "expires": record["expires"]})
    return True, signed


def list_mandates(workspace: str = "") -> list:
    """Live council-mandates, with how far they can be trusted."""
    out = []
    for rec, _ in _mandate_records():
        if workspace and str(rec.get("workspace") or "") != workspace:
            continue
        out.append({
            "grant_id": rec.get("grant_id"), "decision_id": rec.get("decision_id"),
            "task_id": rec.get("task_id"), "seat": rec.get("seat"),
            "role": rec.get("role"), "route": rec.get("route"),
            "expires": rec.get("expires"), "attestation": attest.verify(rec),
            "expired": _expired(rec),
        })
    return out
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `C:/Python314/python.exe -m pytest tests/test_council_mandates.py -q`
Expected: all pass (19 tests).

- [ ] **Step 5: Commit**

```bash
git add brain/grants.py tests/test_council_mandates.py
git commit -m "feat(grants): council-mandate mint/check/burn from attested decisions"
```

---

### Task 4: Witness verbs `attest-decision` and `mint-council-mandate` (service.py)

**Files:**
- Modify: `brain/service.py` (imports, `_dispatch_client` at ~512, handlers after `_handle_grant_bypass` at ~865)
- Create: `tests/test_witness_council.py` (Windows-only pipe round-trip)

**Interfaces:**
- Consumes: `grants.validate_mandate_mint` and `grants.MANDATE_KIND` (Task 3, lazily imported inside the handler), `topology._validate_council_grants` and `topology.COUNCIL_GRANTS_KEY` (Task 1), `attest.sign`, `_safe_token`, `seal_dacl`, `_write_pipe_response`.
- Produces: pipe actions `attest-decision` (signs `decision.json` re-read from the vault, never a caller-supplied dict) and `mint-council-mandate` (re-runs every gate against on-disk state — including the operator pin under installed trust — before signing), both crypto-gated and **not** elevation-gated.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_witness_council.py`:

```python
# -*- coding: utf-8 -*-
"""Phase 3 witness verbs: attest-decision and mint-council-mandate over the real pipe."""

import json
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path

import tests.harness as h
from brain import attest, grants, paths, service, witness

from tests.test_council_mandates import (_authorized_decision, _write_topology)


@unittest.skipUnless(sys.platform == "win32",
                     "named pipe witness service is Windows-only")
class WitnessCouncilVerbs(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("witness-council")
        _write_topology(self.slug)
        self.vault = Path(paths.VAULT).resolve()
        self.tid, self.decision = _authorized_decision(self.slug)
        self.pipe = r"\\.\pipe\test-witness-council-" + uuid.uuid4().hex[:8]
        self.stop_event = threading.Event()
        self.thread = threading.Thread(
            target=service.run_pipe_server,
            kwargs={"pipe_name": self.pipe, "stop_event": self.stop_event,
                    "vault_dir": self.vault},
            daemon=True,
        )
        self.thread.start()
        time.sleep(0.2)

    def tearDown(self):
        self.stop_event.set()
        try:
            witness.transact({"action": "ping"}, pipe_name=self.pipe, timeout=0.2)
        except Exception:
            pass

    def _decision_path(self):
        return self.vault / "workspaces" / self.slug / "deliberation" / self.tid / "decision.json"

    def test_attest_then_mint_round_trip(self):
        path = self._decision_path()
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("attestation", None)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        self.assertEqual(attest.UNSIGNED, attest.verify(data))

        resp = witness.transact({"action": "attest-decision", "workspace": self.slug,
                                 "task_id": self.tid,
                                 "decision_id": self.decision["decision_id"]},
                                pipe_name=self.pipe, timeout=10.0)
        self.assertEqual("ok", resp.get("status"), resp)
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(attest.VERIFIED, attest.verify(on_disk))

        resp = witness.transact({"action": "mint-council-mandate", "workspace": self.slug,
                                 "decision_id": self.decision["decision_id"],
                                 "seat": "qoder", "role": "orchestrator",
                                 "source": "qoder", "target": "agy", "ttl_seconds": 300},
                                pipe_name=self.pipe, timeout=10.0)
        self.assertEqual("ok", resp.get("status"), resp)
        self.assertEqual(attest.VERIFIED, attest.verify(resp["mandate"]))
        rec, _ = grants.find_mandate("qoder", "qoder", "agy", self.tid,
                                     "orchestrator", self.slug)
        self.assertIsNotNone(rec)

    def test_mint_verb_refuses_unattested_decision(self):
        path = self._decision_path()
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("attestation", None)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        resp = witness.transact({"action": "mint-council-mandate", "workspace": self.slug,
                                 "decision_id": self.decision["decision_id"],
                                 "seat": "qoder", "role": "orchestrator",
                                 "source": "qoder", "target": "agy", "ttl_seconds": 300},
                                pipe_name=self.pipe, timeout=10.0)
        self.assertEqual("error", resp.get("status"))
        self.assertIn("not witness-attested", resp.get("error", ""))
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `C:/Python314/python.exe -m pytest tests/test_witness_council.py -q`
Expected: both fail with `{"status": "error", "error": "unknown action: attest-decision"}`.

- [ ] **Step 3: Implement the verbs**

In `brain/service.py`, add `import yaml` to the imports (after `import uuid`).

In `_dispatch_client`, after the `exec` branch and before the elevation-gated pair, add:

```python
    if action in ("attest-decision", "mint-council-mandate"):
        # Crypto-gated, never elevation-gated: the inputs must already be attested,
        # so any agent may ask — and the witness refuses unless the chain holds.
        if action == "attest-decision":
            _handle_attest_decision(h_pipe, req, vault, logger, kernel32)
        else:
            _handle_mint_council_mandate(h_pipe, req, vault, logger, kernel32)
        return
```

After `_handle_grant_bypass`, add:

```python
def _handle_attest_decision(h_pipe, req: dict, vault: Path, logger: logging.Logger, kernel32):
    """Sign the AUTHORIZED decision re-read from the vault, never a caller dict."""
    workspace = req.get("workspace", "")
    task_id = req.get("task_id", "")
    decision_id = req.get("decision_id", "")
    if not (_safe_token(workspace) and _safe_token(task_id) and _safe_token(decision_id)):
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": "invalid workspace/task/decision token"},
                             kernel32)
        return
    path = vault / "workspaces" / workspace / "deliberation" / task_id / "decision.json"
    try:
        decision = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": f"cannot read decision: {exc}"}, kernel32)
        return
    if (str(decision.get("decision_id") or "") != decision_id
            or str(decision.get("task_id") or "") != task_id
            or decision.get("status") != "AUTHORIZED"):
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": "decision is not an AUTHORIZED record "
                                               "for this task"}, kernel32)
        return
    try:
        signed = attest.sign(decision)
    except Exception as exc:
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": f"signing failed: {exc}"}, kernel32)
        return
    path.write_text(json.dumps(signed, indent=2, default=str) + "\n", encoding="utf-8")
    try:
        seal_dacl(path, 0o644)
    except Exception:
        pass
    _write_pipe_response(h_pipe, {"status": "ok", "decision": signed}, kernel32)


def _handle_mint_council_mandate(h_pipe, req: dict, vault: Path,
                                 logger: logging.Logger, kernel32):
    """Re-run every mandate gate against on-disk state, then sign."""
    from . import grants, topology

    workspace = req.get("workspace", "")
    decision_id = req.get("decision_id", "")
    seat = req.get("seat", "")
    role = req.get("role", "")
    source = req.get("source", "")
    target = req.get("target", "")
    try:
        ttl_seconds = int(req.get("ttl_seconds") or 0)
    except (TypeError, ValueError):
        ttl_seconds = 0
    if not all(_safe_token(v) for v in (workspace, decision_id, seat, role, source, target)):
        _write_pipe_response(h_pipe, {"status": "error", "error": "invalid token in request"},
                             kernel32)
        return

    if attest.installed():
        pinned, detail = topology.policy_is_pinned(vault, workspace)
        if not pinned:
            _write_pipe_response(h_pipe, {
                "status": "error",
                "error": f"council_grants policy is not operator-pinned: {detail}",
            }, kernel32)
            return

    decision = None
    room = vault / "workspaces" / workspace / "deliberation"
    if room.is_dir():
        for d in sorted(room.iterdir()):
            p = d / "decision.json"
            if not p.is_file():
                continue
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if str(data.get("decision_id") or "") == decision_id:
                decision = data
                break

    policy = None
    topo_path = vault / "workspaces" / workspace / "meta" / "topology.yaml"
    try:
        raw = yaml.safe_load(topo_path.read_text(encoding="utf-8")) if topo_path.exists() else None
        if isinstance(raw, dict):
            policy = raw.get(topology.COUNCIL_GRANTS_KEY)
            if policy is not None:
                topology._validate_council_grants(policy)
    except Exception as exc:
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": f"policy unreadable: {exc}"}, kernel32)
        return

    grants_dir = vault / "grants"
    count = 0
    candidates = list(grants_dir.glob("mandate_*.json")) \
        + list((grants_dir / "used").glob("mandate_*.json"))
    for p in candidates:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (str(rec.get("kind") or "") == grants.MANDATE_KIND
                and str(rec.get("decision_id") or "") == decision_id):
            count += 1

    ok, why = grants.validate_mandate_mint(decision, seat, role, source, target,
                                           ttl_seconds, policy, count)
    if not ok:
        _write_pipe_response(h_pipe, {"status": "error", "error": why}, kernel32)
        return

    nonce = os.urandom(16).hex()
    now = datetime.now(timezone.utc)
    record = {
        "kind": grants.MANDATE_KIND,
        "grant_id": f"mandate_{nonce[:12]}",
        "nonce": nonce,
        "decision_id": decision_id,
        "task_id": str(decision.get("task_id") or ""),
        "seat": seat,
        "role": role,
        "route": {"from": source, "to": target},
        "workspace": workspace,
        "issued": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires": (now + timedelta(seconds=ttl_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "single_use": True,
        "minted_by": "witness",
    }
    try:
        signed = attest.sign(record)
    except Exception as exc:
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": f"signing failed: {exc}"}, kernel32)
        return
    grants_dir.mkdir(parents=True, exist_ok=True)
    grant_file = grants_dir / f"{record['grant_id']}.json"
    grant_file.write_text(json.dumps(signed, indent=2, default=str) + "\n", encoding="utf-8")
    try:
        seal_dacl(grant_file, 0o644)
    except Exception:
        pass
    _write_pipe_response(h_pipe, {"status": "ok", "mandate": signed}, kernel32)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `C:/Python314/python.exe -m pytest tests/test_witness_council.py tests/test_witness.py -q`
Expected: all pass (2 new + the existing witness suite; both run on this Windows host).

- [ ] **Step 5: Commit**

```bash
git add brain/service.py tests/test_witness_council.py
git commit -m "feat(witness): crypto-gated attest-decision and mint-council-mandate verbs"
```

---

### Task 5: `can_route` mandate branch (topology.py)

**Files:**
- Modify: `brain/topology.py` (`can_route` at line 165)
- Modify: `tests/test_council_mandates.py` (append class)

**Interfaces:**
- Consumes: `grants.check_mandate` (Task 3, lazily imported so no import cycle).
- Produces: `topology.can_route(source, target, workspace="", task_id="", role="") -> tuple[bool, str]`; a mandate success returns a reason starting with `council-mandate:`; static edges always win and are reported unchanged.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_council_mandates.py`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `C:/Python314/python.exe -m pytest tests/test_council_mandates.py -q -k "CanRouteMandate"`
Expected: `TypeError: can_route() got an unexpected keyword argument 'task_id'`.

- [ ] **Step 3: Implement the branch**

In `brain/topology.py`, change the signature to:

```python
def can_route(source: str, target: str, workspace: str = "",
              task_id: str = "", role: str = "") -> tuple[bool, str]:
```

Extend the docstring with one line: `A live council-mandate authorizes an otherwise-undeclared route for exactly one task; it is validated here and burned at dispatch.`

Replace the final `return _escape(slug, source, target, _denial(seats, source, target))` with:

```python
    if task_id and role:
        from . import grants
        ok, why = grants.check_mandate(seat=source, source=source, target=target,
                                       task_id=task_id, role=role, workspace=slug)
        if ok:
            return True, f"council-mandate: {why}"

    return _escape(slug, source, target, _denial(seats, source, target))
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `C:/Python314/python.exe -m pytest tests/test_council_mandates.py tests/test_dispatch_route.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add brain/topology.py tests/test_council_mandates.py
git commit -m "feat(topology): accept live council-mandates for exact (seat, role, task, route)"
```

---

### Task 6: Burn the mandate at dispatch (dispatch.py)

**Files:**
- Modify: `brain/dispatch.py` (`dispatch` at line 250, route check at 262, before session creation at ~287)
- Modify: `tests/test_council_mandates.py` (append class)

**Interfaces:**
- Consumes: `deliberation.elected_role` (Task 2), `topology.can_route(..., task_id=, role=)` (Task 5), `grants.consume_mandate` (Task 3).
- Produces: dispatch that spends a mandate exactly once, refuses to launch if the burn fails, and spends nothing on static-edge routes.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_council_mandates.py` (add `import sys` at the top of the file if not already present — it is; and `from brain import dispatch` — extend the existing import line):

```python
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
```

Also extend the module import line to `from brain import (attest, board, const, deliberation, dispatch, grants, topology, workspaces as ws_mod)`.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `C:/Python314/python.exe -m pytest tests/test_council_mandates.py -q -k "DispatchBurn"`
Expected: `TopologyError: dispatch denied by topology: no routing edge from 'qoder' to 'agy'` on the first test (dispatch does not yet pass `task_id`/`role`, so no mandate is seen).

- [ ] **Step 3: Implement the burn**

In `brain/dispatch.py`, replace the route-check block:

```python
    caller = board.resolve_agent(os.environ.get("BRAIN_AGENT", "").strip())
    from . import topology
    allowed, reason = topology.can_route(caller, canonical, workspace=slug)
```

with:

```python
    caller = board.resolve_agent(os.environ.get("BRAIN_AGENT", "").strip())
    from . import deliberation, topology
    elected = deliberation.elected_role(task_id, caller, slug)
    allowed, reason = topology.can_route(caller, canonical, workspace=slug,
                                         task_id=task_id, role=elected)
```

Then, after the `if argv is None:` block and before `directory = run_dir(slug)`, add:

```python
    # A mandate buys exactly one launch: spend it first, so an unburnable mandate
    # aborts the dispatch instead of leaving a used authority on disk.
    if reason.startswith("council-mandate:"):
        from . import grants
        spent, spend_why = grants.consume_mandate(caller, caller, canonical, task_id,
                                                  elected, slug)
        if not spent:
            return {
                "ok": False, "agent": canonical, "task_id": task_id, "workspace": slug,
                "detail": f"council-mandate could not be burned, dispatch refused: {spend_why}",
            }
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `C:/Python314/python.exe -m pytest tests/test_council_mandates.py tests/test_dispatch.py tests/test_dispatch_route.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add brain/dispatch.py tests/test_council_mandates.py
git commit -m "feat(dispatch): burn council-mandate before launch; refuse if unburnable"
```

---

### Task 7: CLI `brain mandate mint | list`

**Files:**
- Modify: `brain/cli.py` (handler next to `cmd_grants` at 1262, parser next to `add("grants", ...)` at 2313, `HANDLERS` at ~2407)
- Modify: `tests/test_council_mandates.py` (append class)

**Interfaces:**
- Consumes: `grants.mint_council_mandate`, `grants.list_mandates`.
- Produces: `brain mandate list` (live mandates, trust state) and `brain mandate mint --decision <id> --seat <s> --role <r> --to <t> [--source <s>] [--ttl N] [-w ws]`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_council_mandates.py`:

```python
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
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `C:/Python314/python.exe -m pytest tests/test_council_mandates.py -q -k "MandateCli"`
Expected: `SystemExit: 2` / `invalid choice: 'mandate'` from argparse.

- [ ] **Step 3: Implement the command**

In `brain/cli.py`, after `cmd_grants` add:

```python
def cmd_mandate(args, out, cfg):
    from . import grants
    action = getattr(args, "action", "") or "list"
    workspace = getattr(args, "workspace", "") or ""

    if action == "list":
        rows = grants.list_mandates(workspace=workspace)
        payload = {"trust_mode": attest.mode(), "mandates": rows}
        lines = [f"== COUNCIL MANDATES == ({attest.mode()})"]
        if not rows:
            lines.append("  none live. Mint one from an attested decision:\n"
                         "    brain mandate mint --decision <id> --seat <seat> "
                         "--role <role> --to <target> --ttl 600")
        for m in rows:
            route = m.get("route") or {}
            flag = "EXPIRED" if m["expired"] else str(m["attestation"]).upper()
            lines.append(f"  {m['grant_id']}  {m['seat']}={m['role']}  "
                         f"{route.get('from')}->{route.get('to')}  {flag}  "
                         f"until {m['expires']}")
        return out.payload(payload, "\n".join(lines))

    if action == "mint":
        if not (args.decision and args.seat and args.role and args.target):
            raise BrainError("mandate mint needs --decision, --seat, --role and --to")
        source = args.source or args.seat
        ok, result = grants.mint_council_mandate(
            args.decision, args.seat, args.role, source, args.target,
            ttl_seconds=args.ttl, workspace=workspace)
        if not ok:
            raise BrainError(f"mint refused: {result}")
        route = result.get("route") or {}
        return out.payload(
            {"mandate": result},
            f"minted {result['grant_id']}: {result['seat']}={result['role']} "
            f"{route.get('from')}->{route.get('to')} until {result['expires']}")

    raise BrainError(f"unknown mandate action: {action!r}")
```

In `build_parser`, after the `add("grants", ...)` line add:

```python
    man = add("mandate", "mint and list council-mandates derived from an attested decision")
    man.add_argument("action", nargs="?", default="list", choices=["mint", "list"])
    man.add_argument("--decision", default="", help="decision ID")
    man.add_argument("--seat", default="", help="elected seat the mandate covers")
    man.add_argument("--role", default="", choices=list(const.ROLES), help="elected role")
    man.add_argument("--to", default="", dest="target", help="target seat of the route")
    man.add_argument("--source", default="", help="source seat of the route (defaults to --seat)")
    man.add_argument("--ttl", type=int, default=600, help="validity window in seconds")
```

In `HANDLERS`, extend the grants line to:

```python
    "bypass-grant": cmd_bypass_grant, "grants": cmd_grants, "mandate": cmd_mandate,
```

Do **not** add `mandate` to the lock-exempt list: mint writes `grants/` and should serialize with other mutations.

- [ ] **Step 4: Run the test to verify it passes**

Run: `C:/Python314/python.exe -m pytest tests/test_council_mandates.py tests/test_cli.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add brain/cli.py tests/test_council_mandates.py
git commit -m "feat(cli): brain mandate mint|list for attested council decisions"
```

---

### Task 8: Full suite green

**Files:** none new.

- [ ] **Step 1: Run the full suite**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/ -q` from `D:\projects\second-brain`
Expected: every test passes; passed count = 551 + 30 new (4 policy + 4 attestation + 11 mint/check + 2 witness + 5 can_route + 3 dispatch + 1 CLI), 1 skipped, 1 xfailed, no new skips or xfails. Report the number pytest actually prints.

- [ ] **Step 2: If anything fails, fix forward**

Do not skip or weaken a failing test. Re-run the failing module alone, then the full suite again.

- [ ] **Step 3: Final commit if Step 1 required fixes**

```bash
git add brain/ tests/
git commit -m "test(dynamic-roles): full-suite green for Phase 3"
```

---

## Operator step (NOT for the implementing agent)

After the code lands and the suite is green, the operator adds to `workspaces/second-brain/meta/topology.yaml` — only with explicit approval, since this is the policy the council operates under:

```yaml
council_grants:
  allowed_roles: [orchestrator, planner, builder, reviewer, tester]
  max_ttl_seconds: 3600
  max_mandates_per_decision: 8
```

Then pin it (`brain topology second-brain pin`) so installed trust enforces that the policy is the approved one. This step is deliberately outside the builder's task: an agent must not author its own authority policy.

## Self-review notes

- Spec coverage: policy block (Task 1), attestation anchor (Task 2), `council-mandate` kind + bounds (Task 3), witness mint verb (Task 4), `can_route` branch + never-override-signed-edge (Task 5), burn-on-dispatch (Task 6), operator CLI (Task 7). Design's "witness mints non-interactively because inputs are cryptographically gated" is implemented as: witness re-reads decision and policy from disk and re-runs `validate_mandate_mint`.
- The burn happens immediately before launch (after argv resolution, before session/Popen): a failed burn refuses the dispatch; a crash after the burn only wastes a mandate, never leaves a used authority alive.
- `check_mandate` is spend-free; only `consume_mandate` retires the file, matching the design's explicit difference from bypass grants.
- Test count math will be corrected by the actual pytest output at Task 8; no number is asserted in advance.
