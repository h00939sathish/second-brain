# Dynamic Roles Phase 4 — Auto-Trigger Dispatch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A hard card at dispatch entry debates in a council room, gets an AUTHORIZED decision, mints/reuses the route authority it needs, and dispatches the elected builder; easy cards and non-execution dispatches are unchanged.

**Architecture:** One trigger inside `brain/dispatch.py:dispatch()` (so `daemon.auto_cycle` inherits it — it calls `dispatch`). The orchestration lives in a new `brain/autotrigger.py`: classify → run council → adjudicate → pick the elected builder → reuse/mint a council-mandate only when the signed topology does not already allow the route → return either an authority result or a blocked result. Dispatch returns `{"ok": False, "blocked": True, ...}` on any refusal, opening no session and never falling back to a direct dispatch.

**Tech Stack:** Python 3.14, pytest + unittest, existing `board`/`debate_loop`/`deliberation`/`grants`/`topology` modules.

**Spec:** docs/superpowers/specs/2026-11-15-dynamic-roles-debate-layer-design.md (Phase 4, lines 168-185)

## Global Constraints

- Baseline before this phase: **583 passed, 1 skipped, 1 xfailed, 48 subtests** (Phase 3 closed at commit `5e4161a`). Full suite must stay green with only the new tests added.
- Never skip, delete or weaken a test. Red first: run the new test, paste the failure, then implement.
- No `--force`, no push. Do not edit `workspaces/second-brain/meta/topology.yaml` (operator-only). Do not touch `C:\Users\h0093\.claude\settings.json`, `C:\Users\h0093\.codex\config.toml`, `C:\Users\h0093\.qoder\settings.json`.
- Tests redirect the vault through `tests/harness.py`; every test file imports `tests.harness as h` first.
- Full-suite command (from the vault root): `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/ -q` (~6.5 min).

## Locked decisions (read before Task 1)

1. **Trigger scope**: only pre-execution dispatches — card status in `("backlog", "planning", "ready", "coordinating")`. `running` (resume), `review` (reviewer hand-off) and `done` are untouched, so a hard review card dispatched to agy is never redirected to a builder.
2. **Complexity input**: `board.complexity(f"{title}\n{body}")`. Threshold and keywords stay in `const` (3 / `COMPLEX_KEYWORDS`).
3. **Signed edges win**: if `topology.can_route(caller, target)` already allows the route, no mandate is minted. A mandate is only minted when the static gate would deny, so the signed topology is never overridden and policy counts are not wasted.
4. **Mandate authority**: the mandate is `(seat=caller, role=caller's elected role, source=caller, target=elected builder, task, workspace)` — the exact tuple Phase 3 burns at dispatch. A caller with no elected role cannot mint; that is an honest refusal, not a fallback.
5. **Risk widening**: `fm.risk` in `("high", "critical")` adds the caller to the room's participants and debates 3 rounds instead of 2. The caller acknowledges but takes no debate turn.
6. **Idempotency**: an AUTHORIZED decision on disk is reused; a live mandate for the exact tuple is reused; a spent/expired one is re-minted (policy count bound still governs).
7. **Honest failure**: any blocked debate/adjudication/mint returns `{"ok": False, "blocked": True, "detail": ...}` and leaves the card where the council left it (coordinating or ready). No direct fallback, ever.
8. **Operator step (not the builder's)**: live topology gains a `council_grants` block and a signed pin before real hard-card dispatch works in this workspace. Tests use temp vaults with their own topology.

---

### Task 1: Decision lookups in `deliberation.py`

**Files:**
- Modify: `brain/deliberation.py`
- Test: `tests/test_autotrigger.py` (create)

**Interfaces:**
- Produces: `decision_for_task(task_id: str, workspace: str = "") -> Optional[dict]`; `elected_seat(decision: dict, role: str) -> str`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_autotrigger.py`:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_autotrigger.py -q`
Expected: FAIL — `AttributeError: module 'brain.deliberation' has no attribute 'decision_for_task'`

- [ ] **Step 3: Implement the helpers**

In `brain/deliberation.py`, after `load_decision` (around line 55), add:

```python
def decision_for_task(task_id: str, workspace: str = "") -> Optional[dict]:
    """The sealed decision record for a task, or None when none was authorized."""
    slug = workspace or ws_mod.default_workspace()
    path = room_dir(task_id, slug) / "decision.json"
    if not path.exists():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def elected_seat(decision: dict, role: str) -> str:
    """The agent elected to `role` in this decision, or ''."""
    if not isinstance(decision, dict) or not role:
        return ""
    for seat, elected in (decision.get("elected_roles") or {}).items():
        if elected == role:
            return str(seat)
    return ""
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_autotrigger.py -q`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add brain/deliberation.py tests/test_autotrigger.py
git commit -m "feat(deliberation): decision_for_task and elected_seat lookups"
```

---

### Task 2: Observer participants in `debate_loop.run_for_task`

**Files:**
- Modify: `brain/debate_loop.py:434-508`
- Test: `tests/test_autotrigger.py`

**Interfaces:**
- Produces: `run_for_task(task_id, workspace="", rounds=2, verbose=False, extra_participants=None) -> dict` — extra participants are added to `required_participants` and post an ACKNOWLEDGEMENT, but take no debate turn.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_autotrigger.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_autotrigger.py::TestRunForTaskObservers -q`
Expected: FAIL — `TypeError: run_for_task() got an unexpected keyword argument 'extra_participants'`

- [ ] **Step 3: Implement**

In `brain/debate_loop.py`, change the signature and the room/ack block:

```python
def run_for_task(task_id: str, workspace: str = "", rounds: int = 2,
                 verbose: bool = False, extra_participants=None) -> dict:
```

After `live = [s for s in seats if s.available]` and the `len(live) < 2` guard, add:

```python
    observers = [board.resolve_agent(p) or p for p in (extra_participants or [])]
    observers = [p for p in observers if p not in {s.agent for s in live}]
```

Change the `open_room` call to include them:

```python
    if not deliberation.has_room(task_id, slug):
        deliberation.open_room(task_id, workspace=slug, mode="council",
                               participants=[s.agent for s in live] + observers)
```

After the live-seat acknowledgement loop, add:

```python
    for observer in observers:
        deliberation.post_message(task_id, sender=observer, msg_type="ACKNOWLEDGEMENT",
                                  body="Joined the council as an observer.",
                                  severity="low", workspace=slug)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_autotrigger.py -q`
Expected: PASS (4 tests)

- [ ] **Step 5: Commit**

```bash
git add brain/debate_loop.py tests/test_autotrigger.py
git commit -m "feat(debate_loop): observer participants for widened councils"
```

---

### Task 3: `brain/autotrigger.py` — classify and run the council

**Files:**
- Create: `brain/autotrigger.py`
- Test: `tests/test_autotrigger.py`

**Interfaces:**
- Produces: `classify(task) -> tuple[bool, int, list]`; `council_risk(task) -> str`; `run_council(task_id, slug, caller, risk) -> dict`

- [ ] **Step 1: Write the failing tests**

Append:

```python
from brain import autotrigger


class TestClassify(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase4")

    def _task(self, title, body=""):
        task = board.create_task(title=title, workspace=self.slug, agent="opencode")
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
            self._task("tidy up", body="refactor the database schema pipeline"))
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_autotrigger.py -q`
Expected: FAIL — `ImportError: cannot import name 'autotrigger'`

- [ ] **Step 3: Implement**

Create `brain/autotrigger.py`:

```python
# -*- coding: utf-8 -*-
"""Phase 4: hard cards debate, elect roles, then dispatch the elected builder."""

from . import board, debate_loop

WIDENED_RISK = ("high", "critical")


def classify(task: dict) -> tuple:
    """(is_hard, score, signals) for a task card, title plus brief."""
    fm = task.get("fm") or {}
    text = f"{fm.get('title') or ''}\n{task.get('body') or ''}"
    return board.complexity(text)


def council_risk(task: dict) -> str:
    fm = task.get("fm") or {}
    return str(fm.get("risk") or "normal").strip().lower() or "normal"


def run_council(task_id: str, slug: str, caller: str, risk: str) -> dict:
    """Debate the card; widened councils add the caller and take an extra round."""
    widened = risk in WIDENED_RISK
    return debate_loop.run_for_task(
        task_id, workspace=slug,
        rounds=3 if widened else 2,
        extra_participants=[caller] if (widened and caller) else None,
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_autotrigger.py -q`
Expected: PASS (10 tests)

- [ ] **Step 5: Commit**

```bash
git add brain/autotrigger.py tests/test_autotrigger.py
git commit -m "feat(autotrigger): classify hard cards and run the council"
```

---

### Task 4: `autotrigger.ensure_authority` — reuse, mint, refuse

**Files:**
- Modify: `brain/autotrigger.py`
- Test: `tests/test_autotrigger.py`

**Interfaces:**
- Produces: `ensure_authority(task_id: str, slug: str, caller: str, default_target: str) -> dict`
  - success: `{"ok": True, "target": seat, "role": caller_role, "decision_id": id, "path": "static"|"mandate-reused"|"mandate-minted"}`
  - refusal: `{"ok": False, "blocked": True, "detail": reason}`

- [ ] **Step 1: Write the failing tests**

Append:

```python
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
```

Notes for the implementer:
- `test_absent_policy_refuses_with_a_reason` and `test_caller_without_an_elected_role_is_refused` rely on `_authorize` succeeding under a policy-less / denying topology — adjudication does not consult `council_grants`, so this is expected.
- `test_elected_builder_overrides_the_card_default` mints `qoder -> agy`; the policy allows `orchestrator`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_autotrigger.py::TestEnsureAuthority -q`
Expected: FAIL — `AttributeError: module 'brain.autotrigger' has no attribute 'ensure_authority'`

- [ ] **Step 3: Implement**

Extend `brain/autotrigger.py` imports and add `ensure_authority`:

```python
from . import board, debate_loop, deliberation, grants, topology


def ensure_authority(task_id: str, slug: str, caller: str, default_target: str) -> dict:
    """The decision + route authority this dispatch needs, or an honest refusal.

    Never spends a mandate — the burn belongs to dispatch.
    """
    found = board.get_task(task_id, slug)
    if not found:
        return {"ok": False, "blocked": True, "detail": f"task {task_id} not found"}
    slug, task = found

    decision = deliberation.decision_for_task(task_id, slug)
    if not decision or decision.get("status") != "AUTHORIZED":
        debate = run_council(task_id, slug, caller, council_risk(task))
        if debate.get("status") != "DEBATED":
            return {"ok": False, "blocked": True,
                    "detail": f"debate blocked: {debate.get('reason') or debate.get('status')}"}
        adjudicated = deliberation.adjudicate(task_id, slug, actor=caller or "control-plane")
        if not adjudicated.get("ok"):
            return {"ok": False, "blocked": True,
                    "detail": (f"adjudication blocked: "
                               f"{adjudicated.get('reason') or adjudicated.get('status')}")}
        decision = adjudicated.get("decision") or {}

    target = deliberation.elected_seat(decision, "builder") or default_target
    role = str((decision.get("elected_roles") or {}).get(caller) or "")
    decision_id = str(decision.get("decision_id") or "")

    static_ok, _why = topology.can_route(caller, target)
    if static_ok:
        return {"ok": True, "target": target, "role": role,
                "decision_id": decision_id, "path": "static"}

    if not role:
        return {"ok": False, "blocked": True,
                "detail": (f"caller {caller or '(none)'} holds no elected role in "
                           f"{decision_id or 'the council'}; cannot mint a route mandate")}

    if grants.find_mandate(caller, caller, target, task_id, role, slug):
        return {"ok": True, "target": target, "role": role,
                "decision_id": decision_id, "path": "mandate-reused"}

    minted, why = grants.mint_council_mandate(decision_id, caller, role,
                                              caller, target, workspace=slug)
    if not minted:
        return {"ok": False, "blocked": True,
                "detail": f"council mandate refused: {why}"}
    return {"ok": True, "target": target, "role": role,
            "decision_id": decision_id, "path": "mandate-minted"}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_autotrigger.py -q`
Expected: PASS (21 tests)

- [ ] **Step 5: Commit**

```bash
git add brain/autotrigger.py tests/test_autotrigger.py
git commit -m "feat(autotrigger): reuse or mint route authority, refuse honestly"
```

---

### Task 5: The dispatch trigger

**Files:**
- Modify: `brain/dispatch.py:250-282`
- Test: `tests/test_autotrigger.py`

**Interfaces:**
- Consumes: `autotrigger.classify`, `autotrigger.ensure_authority`
- Produces: `dispatch.dispatch(...)` returns `{"ok": False, "blocked": True, "detail": ...}` on council refusal; hard pre-execution cards dispatch `auth["target"]` with `auth["role"]`.

- [ ] **Step 1: Write the failing tests**

Append:

```python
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
        _authorize(self.slug, task["id"])
        with mock.patch.object(dispatch, "cli_argv", return_value=self._argv()):
            res = dispatch.dispatch(task["id"], agent="opencode", workspace=self.slug, wait=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(grants.list_mandates(self.slug), [])
        used = list((grants.grants_dir() / "used").glob("mandate_*.json"))
        self.assertEqual(len(used), 1)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_autotrigger.py::TestDispatchTrigger -q`
Expected: FAIL — the hard-card tests debate nothing (`has_room` stays False) and the blocked tests launch a child.

- [ ] **Step 3: Implement**

In `brain/dispatch.py`, replace the block from `caller = board.resolve_agent(...)` through the `can_route` call with:

```python
    caller = board.resolve_agent(os.environ.get("BRAIN_AGENT", "").strip())
    from . import autotrigger, deliberation, topology
    elected = deliberation.elected_role(task_id, caller, slug)
    pre_execution = str(task["fm"].get("status") or "") in (
        "backlog", "planning", "ready", "coordinating")
    hard, _score, _signals = autotrigger.classify(task)
    if hard and pre_execution:
        auth = autotrigger.ensure_authority(task_id, slug, caller, canonical)
        if not auth.get("ok"):
            return {
                "ok": False, "agent": canonical, "task_id": task_id, "workspace": slug,
                "blocked": True,
                "detail": auth.get("detail") or "the council blocked this dispatch",
            }
        canonical = auth["target"]
        elected = str(auth.get("role") or elected)
    allowed, reason = topology.can_route(caller, canonical, workspace=slug,
                                         task_id=task_id, role=elected)
```

(Keep the existing `if not allowed: raise topology.TopologyError(...)` block as-is.)

- [ ] **Step 4: Run tests to verify they pass**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_autotrigger.py -q`
Expected: PASS (26 tests)

- [ ] **Step 5: Commit**

```bash
git add brain/dispatch.py tests/test_autotrigger.py
git commit -m "feat(dispatch): hard cards debate and dispatch the elected builder"
```

---

### Task 6: End-to-end — real room, real decision, real burn

**Files:**
- Test: `tests/test_autotrigger.py`

**Interfaces:**
- Consumes: everything above, with only the seat CLIs mocked.

- [ ] **Step 1: Write the failing test**

Append:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_autotrigger.py::TestEndToEndCouncilDispatch -q`
Expected: FAIL if any wiring is wrong (e.g. `elected_role` not fed from the decision, or the session opens before the debate).

- [ ] **Step 3: Fix only real wiring gaps this test exposes**

If `run_for_task` elects fewer roles than expected, align the `self_select` side effects with `ROUND_ROLES` order (`const.ROLE_DUTIES`) — do not change production election semantics.

- [ ] **Step 4: Run test to verify it passes**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_autotrigger.py -q`
Expected: PASS (27 tests)

- [ ] **Step 5: Commit**

```bash
git add tests/test_autotrigger.py
git commit -m "test(autotrigger): end-to-end council to elected-builder dispatch"
```

---

### Task 7: Full suite and hand-off

- [ ] **Step 1: Run the full suite**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/ -q`
Expected: **610 passed, 1 skipped, 1 xfailed** (583 + 27 new), 48 subtests, no new skips.

- [ ] **Step 2: Commit any missed file, then hand off**

```bash
git status --porcelain
git add brain/deliberation.py brain/debate_loop.py brain/autotrigger.py brain/dispatch.py tests/test_autotrigger.py
git commit -m "feat(dynamic-roles): Phase 4 auto-trigger dispatch"   # only if Step 1 left changes
```

Hand off to **agy** (topology denies `opencode -> qoder`; agy is the reviewer seat) with the failing-then-passing evidence and test status. Do not move the card to done.

---

## Operator step (after the builder hands off, operator only)

Add to `workspaces/second-brain/meta/topology.yaml` and pin it (operator signs; no agent runs this):

```yaml
council_grants:
  allowed_roles: [orchestrator, planner, builder, reviewer, tester]
  max_ttl_seconds: 3600
  max_mandates_per_decision: 8
```

Until the pin exists, hard-card dispatch in this workspace refuses with `no council_grants policy declared in topology.yaml` — the designed honest failure.

## Self-review notes

- Trigger covers `daemon.auto_cycle` because auto-cycle calls `dispatch.dispatch`; instrumenting both would double-debate.
- `review`/`running` dispatches are exempt so reviewer hand-offs are never redirected.
- Phase 3 semantics are untouched: `can_route` still validates without spending; only `dispatch` burns.
- Known limit (filed as t-20261116-f5d8f6): under installed trust the witness attests any agent-writable AUTHORIZED `decision.json`; this phase inherits that boundary and does not widen it.
