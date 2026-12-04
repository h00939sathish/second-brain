# Dynamic Roles Phase 2 — Debate → Decision → Elected Roles: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Connect the debate loop to the deliberation room so a hard task debates with live seats, mirrors every turn into the room, elects execution roles first-claim-wins, and adjudicates only when a builder and a reviewer were elected.

**Architecture:** `deliberation.open_room` derives participants from the real liveness probe instead of a hardcoded roster. A new `debate_loop.run_for_task` drives `run_loop`, mirrors turns as room messages, submits one formal proposal, runs an election turn, and persists `elected_roles` into the room context. `adjudicate` gains a council-only role quorum and carries `elected_roles` into the decision record. A new `brain deliberate run` CLI action drives it. No grants, topology, or dispatch changes (those are Phases 3–4).

**Tech Stack:** Python 3.14 (`C:/Python314/python.exe`), stdlib unittest via `tests/harness.py`, existing `brain` package. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-11-15-dynamic-roles-debate-layer-design.md` (Phase 2 section). Phase 1 (canonical roles) is committed: `const.ROLES = ("orchestrator", "planner", "builder", "reviewer", "tester")`, `debate_loop.ROUND_ROLES = dict(const.ROLE_DUTIES)`, every seat eligible for every role.

## Global Constraints

- Canonical role set, verbatim: `("orchestrator", "planner", "builder", "reviewer", "tester")`. Never invent role names.
- Work in `D:\projects\second-brain`. Python is `C:/Python314/python.exe`. Engine: `C:/Python314/python.exe engine.py <cmd>`.
- Full suite command (seat-neutral, from the vault root, Git Bash): `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/ -q`. Baseline at dispatch: **539 passed, 1 skipped, 1 xfailed, 48 subtests**. This plan adds 12 tests → expect **551 passed, 1 skipped, 1 xfailed, 48 subtests**. Report the numbers you actually ran.
- NEVER skip, delete, or weaken a test to get green. The only permitted changes to existing tests are the INV-008.5 environment stub in Task 1, the HTTP environment stub in Task 6, and the CLI environment stub in Task 7 (assertions unchanged in all three).
- Red-first: every task writes its failing test, runs it, pastes the failure, then implements.
- Commit after each task. **Do not push.** Do not commit unrelated working-tree files.
- Phase 2 does NOT touch `grants.py`, `topology.yaml`, dispatch authority, or `daemon.auto_cycle` (Phases 3–4).
- Do not end your turn while a command is still running — wait for the result, then end the session and hand off in the same turn.
- Final handoff: `brain end <session-id> --summary "..." --test-status "pytest: 551 passed, 1 skipped, 1 xfailed" --target-agent agy`.

## File Structure

- Modify `brain/deliberation.py` — `open_room` live participants (Task 1); `adjudicate` council quorum + `elected_roles` in decision (Task 4).
- Modify `brain/debate_loop.py` — new `elect_roles` (Task 2) and `run_for_task` (Task 3).
- Modify `brain/cli.py` — `deliberate run` action (Task 5).
- Create `tests/test_debate_election.py` — all 12 new tests (Tasks 1–5).
- Modify `tests/invariants/test_inv008_deliberation.py` — environment stub only in `test_agent_presence_tracking` (Task 1).
- Modify `tests/test_http.py` — environment stub only in `test_deliberation_flow_endpoints` (Task 6, added on resume).
- Modify `tests/test_cli.py` — environment stub only in `TestDeliberationRoom.setUp` (Task 7, added on second resume).

---

### Task 1: `open_room` derives participants from live seats

**Files:**
- Modify: `brain/deliberation.py` (the `if not participants:` block inside `open_room`, currently the hardcoded `["codex", "claude", "opencode", ...]` lists)
- Create: `tests/test_debate_election.py`
- Modify: `tests/invariants/test_inv008_deliberation.py:166-185` (`test_agent_presence_tracking` — stub only)

**Interfaces:**
- Consumes: `debate_loop.probe_all(roles: dict, verbose=True, use_cache=True) -> list[Seat]`, `debate_loop.busy_agents(workspace: str) -> set[str]`, `debate_loop.REAL_SEATS`, `debate_loop.Seat` (fields: `agent, declared_role, healthy, version, busy, probe_note, took_role, turns`; property `available = healthy and not busy`).
- Produces: `open_room(task_id, workspace="", risk="normal", mode="normal", participants=None, ...)` — when `participants is None`, `required_participants` = healthy probe seats minus busy agents; raises `BrainError` when none. Explicit `participants` never probes. Tasks 3 and 4 rely on this signature being unchanged.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_debate_election.py`:

```python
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
```

- [ ] **Step 2: Run to verify red**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_debate_election.py -q`
Expected: **2 failed, 1 passed** — the first test fails because `required_participants` is the hardcoded roster, the second fails because no `BrainError` is raised; the explicit-participants test already passes. Paste the failure output.

- [ ] **Step 3: Implement live participants**

In `brain/deliberation.py`, inside `open_room`, replace this block:

```python
    # Determine required participants if not explicitly provided
    if not participants:
        if mode == "council" or risk in ("high", "critical"):
            participants = ["codex", "claude", "opencode", "antigravity"]
        else:
            participants = ["codex", "claude", "opencode"]
```

with:

```python
    # Determine required participants if not explicitly provided: the live,
    # available seats, not a hardcoded roster that may be dead or busy.
    if not participants:
        from . import debate_loop
        seats = debate_loop.probe_all(dict(debate_loop.REAL_SEATS), verbose=False)
        busy = debate_loop.busy_agents(slug)
        participants = [s.agent for s in seats if s.healthy and s.agent not in busy]
        if not participants:
            raise BrainError("no live available seats: cannot open a deliberation room")
```

`BrainError` is already imported in `deliberation.py`. The lazy import avoids a module cycle (`debate_loop` does not import `deliberation` at top level). The alias-resolution line below (`participants = sorted({board.resolve_agent(p) or p ...})`) stays unchanged.

- [ ] **Step 4: Stub the probe in INV-008.5 (assertions unchanged)**

`tests/invariants/test_inv008_deliberation.py::test_agent_presence_tracking` calls `open_room` without participants; after Step 3 that would fire real CLI probes (minutes of timeouts) inside the suite. Stub the environment, keep every assertion:

Add to the imports at the top of the file:

```python
from unittest import mock
from brain import debate_loop
```

(keep the existing `from brain import board, deliberation, events` line; add `debate_loop` to it or import separately).

Replace only the `open_room` call in `test_agent_presence_tracking`:

```python
        deliberation.open_room(task_id, workspace=self.slug)
```

with:

```python
        seats = [debate_loop.Seat(agent="claude", declared_role="builder", healthy=True)]
        with mock.patch.object(debate_loop, "probe_all", return_value=seats), \
             mock.patch.object(debate_loop, "busy_agents", return_value=set()):
            deliberation.open_room(task_id, workspace=self.slug)
```

Do not touch any other test or assertion in this file.

- [ ] **Step 5: Run to verify green**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_debate_election.py tests/invariants/test_inv008_deliberation.py -q`
Expected: all PASS (3 new + 5 INV-008).

- [ ] **Step 6: Commit**

```bash
git add brain/deliberation.py tests/test_debate_election.py tests/invariants/test_inv008_deliberation.py
git commit -m "feat(deliberation): open_room derives participants from live available seats"
```

---

### Task 2: `elect_roles` — first-claim-wins execution election

**Files:**
- Modify: `brain/debate_loop.py` (insert after `self_select`, before the `# turn` section)
- Modify: `tests/test_debate_election.py` (append class)

**Interfaces:**
- Consumes: `self_select(seat, question, open_roles, roster, taken=None) -> str` (returns one of `open_roles`), `ROUND_ROLES` (canonical order), `Seat.available`.
- Produces: `elect_roles(seats: list[Seat], question: str, roster: str = "") -> dict[str, str]` mapping agent → execution role. Task 3 calls it with the live seats after the debate rounds.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_debate_election.py`:

```python
class ElectRoles(unittest.TestCase):
    def test_first_claim_wins_and_busy_skipped(self):
        seats = [_seat("opencode"), _seat("agy", "reviewer"),
                 _seat("codex", "planner", busy=True)]
        with mock.patch.object(debate_loop, "self_select",
                               side_effect=["builder", "reviewer"]) as sel:
            elected = debate_loop.elect_roles(seats, "q")
        self.assertEqual(elected, {"opencode": "builder", "agy": "reviewer"})
        self.assertEqual(sel.call_count, 2)  # the busy seat is never asked

    def test_stops_when_all_roles_claimed(self):
        seats = [_seat(f"a{i}") for i in range(7)]
        with mock.patch.object(debate_loop, "self_select",
                               side_effect=list(const.ROLES) + ["builder", "builder"]):
            elected = debate_loop.elect_roles(seats, "q")
        self.assertEqual(len(elected), len(const.ROLES))
        self.assertEqual(set(elected.values()), set(const.ROLES))
```

- [ ] **Step 2: Run to verify red**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_debate_election.py::ElectRoles -q`
Expected: 2 ERRORS/FAILURES with `AttributeError: module 'brain.debate_loop' has no attribute 'elect_roles'`. Paste the output.

- [ ] **Step 3: Implement `elect_roles`**

In `brain/debate_loop.py`, after `self_select` and before the `# turn` section comment:

```python
def elect_roles(seats: list[Seat], question: str, roster: str = "") -> dict[str, str]:
    """First-claim-wins execution-role election across available seats.

    Debate roles are per-round and advisory; these are the final execution
    assignments the decision record carries.
    """
    elected: dict[str, str] = {}
    for s in seats:
        if not s.available:
            continue
        remaining = [r for r in ROUND_ROLES if r not in elected.values()]
        if not remaining:
            break
        role = self_select(s, question, remaining, roster, sorted(elected.values()))
        if role:
            elected[s.agent] = role
    return elected
```

- [ ] **Step 4: Run to verify green**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_debate_election.py -q`
Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add brain/debate_loop.py tests/test_debate_election.py
git commit -m "feat(debate): elect_roles first-claim-wins execution election"
```

---

### Task 3: `run_for_task` — debate, mirror, elect, persist

**Files:**
- Modify: `brain/debate_loop.py` (insert after `run_loop`, before `main`)
- Modify: `tests/test_debate_election.py` (append class)

**Interfaces:**
- Consumes: `run_loop(question, rounds=2, workspace="", roles=None, verbose=True) -> {"question", "rounds": [{"round","agent","role","output"}], "seats": [vars(Seat)]}`; `deliberation.has_room/open_room/post_message/submit_proposal/get_room/room_dir`; `board.get_task(task_id, slug) -> (slug, task) | None`; `elect_roles` (Task 2).
- Produces: `run_for_task(task_id: str, workspace: str = "", rounds: int = 2, verbose: bool = False) -> dict` with `status` `"DEBATED"` (plus `task_id`, `elected_roles`, `rounds`, `seats`) or `"BLOCKED"` (plus `reason`, empty `elected_roles`). Room context gains `elected_roles`. Task 4 reads `ctx["elected_roles"]`; Task 5 calls this from the CLI.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_debate_election.py`:

```python
class RunForTask(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase2")
        self.task = board.create_task(title="Hard card", workspace=self.slug,
                                      agent="opencode", files=["brain/x.py"],
                                      coordination_required=True)

    def test_debate_mirrors_turns_and_elects(self):
        seats = [_seat("opencode"), _seat("agy", "reviewer"), _seat("codex", "planner")]
        turns = {"builder": "build plan", "reviewer": "objection: add tests",
                 "planner": "the plan"}
        with mock.patch.object(debate_loop, "probe_all", return_value=seats), \
             mock.patch.object(debate_loop, "busy_agents", return_value=set()), \
             mock.patch.object(debate_loop, "self_select",
                               side_effect=["builder", "reviewer", "planner"] * 2), \
             mock.patch.object(debate_loop, "take_turn",
                               side_effect=lambda s, r, q, t: turns[r]):
            res = debate_loop.run_for_task(self.task["id"], workspace=self.slug, rounds=1)
        self.assertEqual(res["status"], "DEBATED")
        self.assertEqual(res["elected_roles"],
                         {"opencode": "builder", "agy": "reviewer", "codex": "planner"})
        room = deliberation.get_room(self.task["id"], self.slug)
        self.assertEqual(room["context"]["mode"], "council")
        self.assertEqual(room["context"]["required_participants"],
                         ["agy", "codex", "opencode"])
        self.assertEqual(room["context"]["elected_roles"], res["elected_roles"])
        types = [m["type"] for m in room["messages"]]
        self.assertIn("PROPOSAL", types)
        self.assertIn("OBJECTION", types)
        self.assertIn("ACKNOWLEDGEMENT", types)
        self.assertTrue(room["proposals"])

    def test_blocks_with_fewer_than_two_live_seats(self):
        with mock.patch.object(debate_loop, "probe_all", return_value=[_seat("opencode")]), \
             mock.patch.object(debate_loop, "busy_agents", return_value=set()):
            res = debate_loop.run_for_task(self.task["id"], workspace=self.slug)
        self.assertEqual(res["status"], "BLOCKED")
        self.assertEqual(res["elected_roles"], {})
        self.assertFalse(deliberation.has_room(self.task["id"], self.slug))
```

Note: the `self_select` side effect has 6 entries — 3 debate picks (round 1) then 3 election picks. `take_turn` is stubbed so no CLI is ever invoked.

- [ ] **Step 2: Run to verify red**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_debate_election.py::RunForTask -q`
Expected: 2 failures with `AttributeError: module 'brain.debate_loop' has no attribute 'run_for_task'`. Paste the output.

- [ ] **Step 3: Implement `run_for_task`**

In `brain/debate_loop.py`, after `run_loop` and before `main`:

```python
def run_for_task(task_id: str, workspace: str = "", rounds: int = 2,
                 verbose: bool = False) -> dict:
    """Debate a task in a council room, then elect execution roles.

    Mirrors every turn into the room so adjudicate sees real participation,
    and persists elected_roles into the room context for the decision record.
    """
    from . import board, deliberation, workspaces as ws_mod

    slug = workspace or ws_mod.default_workspace()
    found = board.get_task(task_id, slug)
    if not found:
        return {"status": "BLOCKED", "reason": f"task {task_id} not found",
                "elected_roles": {}}
    _, task = found
    question = str(task["fm"].get("title") or task_id)

    seats = probe_all(dict(REAL_SEATS), verbose=verbose)
    busy = busy_agents(slug)
    for s in seats:
        s.busy = s.agent in busy
    live = [s for s in seats if s.available]
    if len(live) < 2:
        return {"status": "BLOCKED",
                "reason": "too few live available seats (need at least 2)",
                "elected_roles": {}}

    if not deliberation.has_room(task_id, slug):
        deliberation.open_room(task_id, workspace=slug, mode="council",
                               participants=[s.agent for s in live])

    # Every live seat is recorded as present, so the participant gate passes
    # even when there are more seats than debate roles.
    for s in live:
        deliberation.post_message(task_id, sender=s.agent, msg_type="ACKNOWLEDGEMENT",
                                  body="Joined the council debate.", severity="low",
                                  workspace=slug)

    result = run_loop(question, rounds=rounds, workspace=slug, verbose=verbose)

    for entry in result["rounds"]:
        role = entry["role"]
        if role == "reviewer":
            msg_type, severity = "OBJECTION", "medium"
        elif role in ("planner", "builder"):
            msg_type, severity = "PROPOSAL", "medium"
        else:
            msg_type, severity = "ACKNOWLEDGEMENT", "low"
        deliberation.post_message(task_id, sender=entry["agent"], msg_type=msg_type,
                                  body=entry["output"] or "(no output)",
                                  severity=severity, workspace=slug)

    plan = [f"{e['agent']} ({e['role']}): {e['output'][:200]}" for e in result["rounds"]]
    deliberation.submit_proposal(task_id, agent=live[0].agent,
                                 plan=plan or ["debate produced no turns"],
                                 files_expected=task["fm"].get("files") or [],
                                 workspace=slug)

    rebuilt = [Seat(**d) for d in result["seats"]]
    live_now = [s for s in rebuilt if s.available]
    roster = "\n".join(f"  - {s.agent} ({s.declared_role})" for s in live_now)
    elected = elect_roles(live_now, question, roster)

    rdir = deliberation.room_dir(task_id, slug)
    ctx = json.loads((rdir / "context.json").read_text(encoding="utf-8"))
    ctx["elected_roles"] = elected
    (rdir / "context.json").write_text(json.dumps(ctx, indent=2), encoding="utf-8")
    for agent, role in elected.items():
        deliberation.post_message(task_id, sender=agent, msg_type="ACKNOWLEDGEMENT",
                                  body=f"Elected execution role: {role}",
                                  severity="low", workspace=slug)

    return {"status": "DEBATED", "task_id": task_id, "elected_roles": elected,
            "rounds": result["rounds"], "seats": result["seats"]}
```

Design points that are deliberate, do not "improve" them:
- Reviewer turns mirror as `OBJECTION` with severity **medium** — high/blocking objections would gate adjudication; debate critique is advisory until a seat raises a real blocking objection.
- `Seat(**d)` works because `run_loop` returns `vars(seat)` and every key is a `Seat` dataclass field.
- `json` is already imported at the top of `debate_loop.py`.

- [ ] **Step 4: Run to verify green**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_debate_election.py -q`
Expected: 7 passed.

- [ ] **Step 5: Commit**

```bash
git add brain/debate_loop.py tests/test_debate_election.py
git commit -m "feat(debate): run_for_task debates, mirrors turns, elects execution roles"
```

---

### Task 4: `adjudicate` — council role quorum + `elected_roles` in the decision

**Files:**
- Modify: `brain/deliberation.py` (`adjudicate`: insert gate after the missing-participants gate; add one key to the decision dict)
- Modify: `tests/test_debate_election.py` (append class)

**Interfaces:**
- Consumes: room context `mode` and `elected_roles` (written by Task 3); existing gates 1–3 (proposals, unresolved objections, participants).
- Produces: council-mode `adjudicate` returns `{"ok": False, "status": "BLOCKED", "reason": "role quorum not met: builder and reviewer must be elected"}` unless both roles appear in `elected_roles.values()`; AUTHORIZED decisions carry `"elected_roles"` (empty dict in normal mode). Phase 3 will attest this decision.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_debate_election.py`:

```python
class CouncilQuorum(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase2")

    def _room(self, elected):
        task = board.create_task(title="Council", workspace=self.slug,
                                 coordination_required=True)
        ctx = deliberation.open_room(task["id"], workspace=self.slug, mode="council",
                                     participants=["opencode", "agy"])
        deliberation.submit_proposal(task["id"], agent="opencode", plan=["do it"],
                                     files_expected=["brain/x.py"], workspace=self.slug)
        deliberation.post_message(task["id"], sender="agy", msg_type="ACKNOWLEDGEMENT",
                                  body="agree", workspace=self.slug)
        if elected is not None:
            rdir = deliberation.room_dir(task["id"], self.slug)
            ctx["elected_roles"] = elected
            (rdir / "context.json").write_text(json.dumps(ctx, indent=2),
                                               encoding="utf-8")
        return task["id"]

    def test_blocks_without_builder_and_reviewer(self):
        tid = self._room({"opencode": "planner"})
        res = deliberation.adjudicate(tid, workspace=self.slug)
        self.assertFalse(res["ok"])
        self.assertIn("role quorum", res["reason"])

    def test_blocks_when_no_election_happened(self):
        tid = self._room(None)
        res = deliberation.adjudicate(tid, workspace=self.slug)
        self.assertFalse(res["ok"])

    def test_authorizes_with_quorum_and_records_elected_roles(self):
        elected = {"opencode": "builder", "agy": "reviewer"}
        tid = self._room(elected)
        res = deliberation.adjudicate(tid, workspace=self.slug)
        self.assertTrue(res["ok"])
        self.assertEqual(res["decision"]["elected_roles"], elected)

    def test_normal_mode_unaffected(self):
        task = board.create_task(title="Normal", workspace=self.slug,
                                 coordination_required=True)
        deliberation.open_room(task["id"], workspace=self.slug,
                               participants=["opencode", "agy"])
        deliberation.submit_proposal(task["id"], agent="opencode", plan=["do it"],
                                     workspace=self.slug)
        deliberation.post_message(task["id"], sender="agy", msg_type="ACKNOWLEDGEMENT",
                                  body="ok", workspace=self.slug)
        res = deliberation.adjudicate(task["id"], workspace=self.slug)
        self.assertTrue(res["ok"])
        self.assertEqual(res["decision"]["elected_roles"], {})
```

- [ ] **Step 2: Run to verify red**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_debate_election.py::CouncilQuorum -q`
Expected: **4 failed** — the two block tests fail (no quorum gate yet, adjudication succeeds), and both decision tests fail with `KeyError: 'elected_roles'` (the key does not exist yet). Paste the output.

- [ ] **Step 3: Implement the quorum gate and decision key**

In `brain/deliberation.py` `adjudicate`, immediately after the missing-participants gate (the `if missing and not force:` block) and before the `# 4. Consensus reached` comment, insert:

```python
    # 4. Council role quorum: the decision must name a builder and a reviewer,
    # or there is nobody elected to execute and check the work.
    if ctx.get("mode") == "council":
        elected = ctx.get("elected_roles") or {}
        if not {"builder", "reviewer"} <= set(elected.values()):
            return {
                "ok": False,
                "status": "BLOCKED",
                "reason": "role quorum not met: builder and reviewer must be elected",
            }
```

Renumber the following comment `# 4. Consensus reached` to `# 5. Consensus reached`.

In the `decision = {...}` dict, add after the `"participants"` line:

```python
        "elected_roles": ctx.get("elected_roles") or {},
```

- [ ] **Step 4: Run to verify green**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_debate_election.py tests/invariants/test_inv008_deliberation.py -q`
Expected: 11 new-file tests passed + 5 INV-008 passed. The INV-008 rooms are normal mode, so the quorum gate must not affect them.

- [ ] **Step 5: Commit**

```bash
git add brain/deliberation.py tests/test_debate_election.py
git commit -m "feat(deliberation): council role quorum and elected_roles in decision record"
```

---

### Task 5: `brain deliberate run` CLI + full suite + handoff

**Files:**
- Modify: `brain/cli.py` (import line 16-19; seat-required tuple line 619; new branch in `cmd_deliberate`; parser choices line 2204-2206)
- Modify: `tests/test_debate_election.py` (append class)

**Interfaces:**
- Consumes: `debate_loop.run_for_task` (Task 3), `cmd_deliberate` seat-attribution guard (`BRAIN_AGENT` required for seat actions).
- Produces: `brain deliberate run --task <id> [-w <slug>] [--max-rounds N]` prints elected roles and the next step (`brain deliberate adjudicate`), or the BLOCKED reason. Exit 0 in both cases (the payload carries the status).

- [ ] **Step 1: Write the failing test**

Append to `tests/test_debate_election.py`:

```python
class CliRun(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("phase2")

    def test_run_action_reports_elected_roles(self):
        task = board.create_task(title="CLI council", workspace=self.slug,
                                 coordination_required=True)
        canned = {"status": "DEBATED", "task_id": task["id"],
                  "elected_roles": {"opencode": "builder", "agy": "reviewer"},
                  "rounds": [], "seats": []}
        old = os.environ.get("BRAIN_AGENT")
        os.environ["BRAIN_AGENT"] = "opencode"
        try:
            with mock.patch.object(debate_loop, "run_for_task",
                                   return_value=canned) as run:
                code, stdout, _ = h.run("deliberate", "run", "--task", task["id"],
                                        "-w", self.slug)
            self.assertEqual(code, 0)
            self.assertIn("opencode: builder", stdout)
            run.assert_called_once()
            self.assertEqual(run.call_args.kwargs.get("workspace"), self.slug)
        finally:
            if old is None:
                os.environ.pop("BRAIN_AGENT", None)
            else:
                os.environ["BRAIN_AGENT"] = old
```

- [ ] **Step 2: Run to verify red**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_debate_election.py::CliRun -q`
Expected: ERROR — argparse rejects the unknown choice `run` (`SystemExit: 2` inside `h.run`). Paste the output.

- [ ] **Step 3: Wire the CLI**

In `brain/cli.py`:

1. Add `debate_loop` to the package import (lines 16-19), keeping alphabetical order:

```python
from . import (agents, attest, board, const, coordination, daemon, debate_loop,
               deliberation, dispatch, events, evidence, frontmatter, grants, goals,
               index, knowledge, l0, maintenance, messaging, seats, squad, store,
               telemetry, topology, tui, vcs, workspaces as ws_mod)
```

2. In `cmd_deliberate`, add `"run"` to the seat-required tuple:

```python
    if action in ("open", "post", "propose", "object", "resolve", "presence", "adjudicate", "run"):
```

3. Add the branch after the `presence` branch and before the `adjudicate` branch:

```python
    if action == "run":
        res = debate_loop.run_for_task(task_id, workspace=slug,
                                       rounds=getattr(args, "max_rounds", 3) or 3)
        if res.get("status") == "DEBATED":
            lines = [f"== COUNCIL DEBATE COMPLETE: {task_id} ==", "  Elected roles:"]
            for agent, role in res["elected_roles"].items():
                lines.append(f"    - {agent}: {role}")
            lines.append(f"  Turns recorded: {len(res['rounds'])}")
            lines.append(f"  Next: brain deliberate adjudicate --task {task_id}")
            return out.payload(res, "\n".join(lines))
        return out.payload(res, f"== COUNCIL DEBATE BLOCKED ==\n  Reason: {res.get('reason')}")
```

4. In the `deliberate` parser, add `"run"` to the action choices:

```python
    delib.add_argument("action", nargs="?", default="status",
                       choices=["open", "post", "propose", "object", "resolve", "presence", "adjudicate", "run", "status", "verify"],
                       help="deliberation action")
```

- [ ] **Step 4: Run to verify green**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_debate_election.py -q`
Expected: 12 passed.

- [ ] **Step 5: Full suite, seat-neutral**

Prerequisite: Task 6's HTTP stub AND Task 7's CLI stub must be applied before this run — without them the suite hangs on real seat probes (Task 6: `test_deliberation_flow_endpoints`; Task 7: `TestDeliberationRoom` in `tests/test_cli.py`).

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/ -q`
Expected: **551 passed, 1 skipped, 1 xfailed, 48 subtests** (539 baseline + 12 new). If any pre-existing test fails, STOP and report — do not weaken it. Paste the summary line.

- [ ] **Step 6: Commit**

```bash
git add brain/cli.py tests/test_debate_election.py
git commit -m "feat(cli): brain deliberate run drives council debate and election"
```

- [ ] **Step 7: End session and hand off (same turn, no orphan)**

```bash
C:/Python314/python.exe engine.py -w second-brain end <session-id> \
  --summary "Phase 2: live-seat rooms, run_for_task debate+mirroring, first-claim-wins election, council role quorum, deliberate run CLI. 12 red-first tests." \
  --test-status "pytest: 551 passed, 1 skipped, 1 xfailed (48 subtests)" \
  --target-agent agy
```

Then move the card to review only if the session-end hook has not already done so. Do NOT push. Do NOT move the card to done — the reviewer closes it after independent verification.

---

### Task 6 (added on resume): environment stub in `tests/test_http.py`

**Why this task exists:** the first build run hung the full suite three times at ~23% (each attempt killed at the 900 s command timeout). Root cause, verified by the reviewer: `test_deliberation_flow_endpoints` POSTs `/api/deliberation/open` **without participants**, which after Task 1 fires `debate_loop.probe_all(REAL_SEATS)` — 8 sequential real CLI probes at up to 120 s each (~16 min). The probe cache is only written after the whole loop completes, so every killed retry starts from zero. Reviewer diagnostic (patched `probe_all` recorder) confirmed the path: `PROBE_CALLS: [['agy', 'claude', 'codex', 'crush', 'freebuff', 'gemini', 'hermes', 'opencode']]`. This is the same class of fix as the INV-008.5 stub in Task 1: environment stub ONLY, every assertion unchanged.

**Files:**
- Modify: `tests/test_http.py` (imports + the open-room POST in `test_deliberation_flow_endpoints`, lines ~108-115)

**Lease:** this file is not in the original session lease. Before editing:
`C:/Python314/python.exe engine.py -w second-brain reserve <session-id> --files tests/test_http.py`

- [ ] **Step 1: Apply the stub**

Add to the imports at the top of `tests/test_http.py`:

```python
from unittest import mock
```

and add `debate_loop` to the existing brain import, keeping alphabetical order:

```python
from brain import board, coordination, debate_loop, http, messaging, store
```

In `test_deliberation_flow_endpoints`, replace only the open-room POST block:

```python
        # Open deliberation room
        status, res = self._post("/api/deliberation/open", {
            "task_id": task_id,
            "workspace": self.slug,
            "risk": "normal",
        })
        self.assertEqual(200, status)
        self.assertTrue(res["success"])
```

with (assertions unchanged; the stub wraps only the POST — `mock.patch.object` patches the module attribute, so it also covers the HTTP server thread):

```python
        # Open deliberation room (stub seat probes: tests never launch real CLIs)
        seats = [debate_loop.Seat(agent="claude", declared_role="builder", healthy=True)]
        with mock.patch.object(debate_loop, "probe_all", return_value=seats), \
             mock.patch.object(debate_loop, "busy_agents", return_value=set()):
            status, res = self._post("/api/deliberation/open", {
                "task_id": task_id,
                "workspace": self.slug,
                "risk": "normal",
            })
        self.assertEqual(200, status)
        self.assertTrue(res["success"])
```

Do not touch any other test or assertion in this file. `post_message` does not validate the sender against participants, so the single-seat stub is sufficient for the rest of the test (post as `agy`, adjudicate BLOCKED).

- [ ] **Step 2: Run to verify green**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_http.py -q`
Expected: all PASS, in seconds (no probe delays). The red state is already on record: three 900 s suite hangs at this test plus the reviewer's probe-path diagnostic — do not re-run the unstubbed suite to "see it hang".

- [ ] **Step 3: Commit**

```bash
git add tests/test_http.py
git commit -m "test(http): stub seat probes in deliberation flow endpoint test"
```

Then continue with Task 7 (CLI stub), then Task 5 Step 5 (full suite), Step 6 (T5 commit), Step 7 (handoff).

---

### Task 7 (added on second resume): environment stub in `tests/test_cli.py`

**Why this task exists:** with Task 6 applied, the full suite hung AGAIN (pytest alive >30 min, zero child processes). Reviewer root-cause, verified in source + process tree: `TestDeliberationRoom` in `tests/test_cli.py` calls `self.delib("open", ...)` WITHOUT `--participants` at four places (lines ~132, 174, 198, 205). `h.run` executes the CLI in-process, so after Task 1 each of those opens fires `debate_loop.probe_all(REAL_SEATS)` — real CLI probes. Evidence: a `freebuff.exe` grandchild spawned 4 minutes into the suite run, orphaned when its wrapper was timeout-killed. On Windows, `subprocess.run(capture_output=True, timeout=...)` kills the direct child on timeout but `communicate()` then blocks FOREVER on stdout/stderr pipes still held open by the orphaned grandchild — so this hang is permanent, not 900 s. The earlier reviewer claim that `test_http.py` was the only unstubbed path was wrong: it missed this indirect CLI path. A full sweep (`grep` of `probe_all`/`open_room`/`"open"` callers across `tests/`) confirms these four calls are the ONLY remaining unstubbed probe path. Same class of fix as Tasks 1 and 6: environment stub ONLY, every assertion unchanged.

**Files:**
- Modify: `tests/test_cli.py` (imports + `TestDeliberationRoom.setUp` only)

**Lease:** this file is not in the original session lease. Before editing:
`C:/Python314/python.exe engine.py -w second-brain reserve <session-id> --files tests/test_cli.py`

- [ ] **Step 1: Apply the stub**

Add to the imports at the top of `tests/test_cli.py`:

```python
from unittest import mock
```

and add `debate_loop` to the existing brain import, keeping alphabetical order:

```python
from brain import cli, const, debate_loop, deliberation, events
```

In `TestDeliberationRoom.setUp`, after `self.task = re.search(...).group(1)`, append (do not touch anything else in the class):

```python
        # Stub seat probes: tests never launch real CLIs. The roster mirrors the
        # pre-T1 high-risk default so the full-quorum test keeps its semantics.
        seats = [debate_loop.Seat(agent=a, declared_role="builder", healthy=True)
                 for a in ("claude", "codex", "opencode", "agy")]
        for name, value in (("probe_all", seats), ("busy_agents", set())):
            patcher = mock.patch.object(debate_loop, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
```

Rationale for the roster: `test_a_stranded_card_is_unstranded_through_the_cli` opens with `--risk high` and no participants, then expects AUTHORIZED after claude proposes, codex objects+resolves, and opencode + antigravity (resolved: agy) answer. Pre-T1 the high-risk default was exactly `["codex", "claude", "opencode", "antigravity"]`, so the stub must yield those four canonical seats or the test's quorum semantics change. The other three unstubbed opens never adjudicate, so the roster is immaterial there; explicit-participant opens bypass the probe entirely. `setUp`-level patching is safe for the whole class: `h.run` is in-process, so `mock.patch.object` on the module attribute covers the CLI path.

- [ ] **Step 2: Run to verify green**

Run: `BRAIN_AGENT= C:/Python314/python.exe -m pytest tests/test_cli.py -q`
Expected: all PASS, in seconds. The red state is already on record: the >30 min suite hang with the orphaned freebuff grandchild — do not re-run the unstubbed suite to "see it hang".

- [ ] **Step 3: Commit**

```bash
git add tests/test_cli.py
git commit -m "test(cli): stub seat probes in deliberation room CLI tests"
```

Then run the full suite (Task 5 Step 5), commit T5 (Step 6), and hand off (Step 7).

---

## Out of scope (do not touch)

- `grants.py`, `topology.yaml`, `can_route`, dispatch burn logic — Phase 3.
- `daemon.auto_cycle`, complexity-triggered dispatch — Phase 4.
- Witness attestation of the decision — Phase 3.
- Any change to existing test assertions (only the INV-008.5 and HTTP environment stubs are permitted).