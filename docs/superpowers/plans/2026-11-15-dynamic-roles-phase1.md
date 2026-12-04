# Dynamic Roles — Phase 1: Role Unification Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the three divergent role vocabularies with one canonical set that debate, squad, and the gate all read, so any live agent can be elected to any role.

**Architecture:** Add `const.ROLES` + `const.ROLE_DUTIES`; re-point squad constants at it; make `debate_loop`, `board.role_of`, and `telemetry` read it; migrate `squad.yaml` once. No debate-wiring, grants, or dispatch changes (those are Phases 2–4).

**Tech Stack:** Python 3.14, unittest via `tests/harness.py`, run with `python -m pytest`.

**Spec:** `docs/superpowers/specs/2026-11-15-dynamic-roles-debate-layer-design.md`

## Global Constraints

- Canonical role set, verbatim: `("orchestrator", "planner", "builder", "reviewer", "tester")`.
- Mapping, verbatim: squad `lead → orchestrator`, squad `qa → tester`; `planner/builder/reviewer` carry over.
- `AGENT_ROLES` stays as a **default affinity** (starting suggestion), never a hard constraint.
- Existing pytest baseline (421 passed / 1 xfailed) must not regress; never skip, delete, or weaken a test. Updating an assertion to an intentionally changed contract (old role name → canonical name) is allowed and must preserve the same behavioral coverage.
- Tests are `unittest.TestCase` using `import tests.harness as h`, `h.reset_vault()`, `h.fresh_workspace(slug)`, `h.run(...)`. Run a file with `python -m pytest tests/test_squad.py -v`.
- Migration is one-time (normalize-on-read then rewrite canonical), not a permanent compatibility shim.
- Commit after each task. Do not push. Do not commit unrelated working-tree files.

---

### Task 1: Canonical role constants

**Files:**
- Modify: `brain/const.py:68-69` (SQUAD_ROLES / DEFAULT_SQUAD_ROLES), `brain/const.py:109-123` (AGENT_ROLES comment)
- Test: `tests/test_roles.py` (create)

**Interfaces:**
- Produces: `const.ROLES: tuple[str, ...]`, `const.ROLE_DUTIES: dict[str, str]`, `const.SQUAD_ROLES == const.ROLES`, `const.DEFAULT_SQUAD_ROLES: dict[str, str]` keyed by canonical roles. Later tasks import these exact names.

- [ ] **Step 1: Write the failing test**

Create `tests/test_roles.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_roles.py -v`
Expected: FAIL — `AttributeError: module 'brain.const' has no attribute 'ROLES'`.

- [ ] **Step 3: Write minimal implementation**

In `brain/const.py`, replace lines 68-69:

```python
SQUAD_ROLES = ("lead", "builder", "reviewer", "qa")
DEFAULT_SQUAD_ROLES = {"lead": "claude", "builder": "codex", "reviewer": "agy", "qa": "opencode"}
```

with:

```python
# ---- canonical roles: one vocabulary for debate, squad, and the gate ----
ROLES = ("orchestrator", "planner", "builder", "reviewer", "tester")
ROLE_DUTIES = {
    "orchestrator": "Chair. Summarise the disagreement, name what is genuinely unresolved, and state what evidence would settle it.",
    "planner": "Draft the position. Argue what the evidence supports, and what would change your mind.",
    "builder": "Decide what to actually do with it: build, defer, or delete. Say which file you would touch first.",
    "reviewer": "Attack it. Name the specific claim that is unsupported, the file:line that breaks it, and the strongest argument against your own prior.",
    "tester": "Prove it. Write and run the test that would catch the failure, and report the measured result.",
}
SQUAD_ROLES = ROLES
DEFAULT_SQUAD_ROLES = {
    "orchestrator": "claude",
    "planner": "codex",
    "builder": "codex",
    "reviewer": "agy",
    "tester": "opencode",
}
```

Update the comment above `AGENT_ROLES` (line 109) to:

```python
# ---- default role affinity per agent (a starting suggestion, NOT a constraint) ----
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_roles.py -v`
Expected: PASS (5 tests).

- [ ] **Step 5: Commit**

```bash
git add brain/const.py tests/test_roles.py
git commit -m "feat(roles): canonical ROLES vocabulary + duties (Phase 1)"
```

---

### Task 2: Squad reads canonical roles + stage mapping + migration

**Files:**
- Modify: `brain/squad.py:26-66` (load_squad), `brain/squad.py:314-344` (route_stage)
- Test: `tests/test_squad.py` (update existing assertions), `tests/test_roles.py` (add migration test)

**Interfaces:**
- Consumes: `const.ROLES`, `const.DEFAULT_SQUAD_ROLES` (Task 1).
- Produces: `squad.load_squad(slug)["roles"]` keyed by canonical roles; `squad.route_stage(status, slug)` mapping `planning/backlog/coordinating→orchestrator`, `running/ready→builder`, `review/blocked→reviewer`, `done→tester`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_roles.py`:

```python
class TestSquadMigration(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("roles-mig")

    def test_legacy_squad_yaml_migrates_to_canonical(self):
        from brain import squad
        squad.save_squad({"name": "old", "roles": {
            "lead": "claude", "builder": "codex", "reviewer": "agy", "qa": "opencode",
        }}, self.slug)
        # Force legacy names onto disk to simulate a pre-Phase-1 file.
        path = squad.squad_path(self.slug)
        path.write_text(
            "name: old\nroles:\n  lead: claude\n  builder: codex\n"
            "  reviewer: agy\n  qa: opencode\n", encoding="utf-8")
        loaded = squad.load_squad(self.slug)
        self.assertEqual("claude", loaded["roles"]["orchestrator"])
        self.assertEqual("opencode", loaded["roles"]["tester"])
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
```

Note: `save_squad` validates against `const.SQUAD_ROLES`; after Task 1 it accepts canonical names. The legacy write bypasses validation to simulate an old file.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_roles.py::TestSquadMigration -v`
Expected: FAIL — `KeyError: 'orchestrator'` (load_squad still returns legacy keys) and route_stage still maps to `lead`.

- [ ] **Step 3: Write minimal implementation**

In `brain/squad.py` `load_squad`, after `raw_roles = data.get("roles") or {}` (line 52), normalize legacy names before the canonical filter:

```python
    raw_roles = data.get("roles") or {}
    _LEGACY = {"lead": "orchestrator", "qa": "tester"}
    if isinstance(raw_roles, dict):
        raw_roles = {_LEGACY.get(r, r): a for r, a in raw_roles.items()}
    roles = dict(const.DEFAULT_SQUAD_ROLES)
    if isinstance(raw_roles, dict):
        for r, a in raw_roles.items():
            if r in const.SQUAD_ROLES and a:
                resolved = board.resolve_agent(str(a))
                roles[r] = resolved or str(a)
```

In `brain/squad.py` `route_stage`, replace the stage→role block (lines 325-334):

```python
    if status in ("planning", "backlog", "coordinating"):
        role_key = "orchestrator"
    elif status in ("running", "ready"):
        role_key = "builder"
    elif status in ("review", "blocked"):
        role_key = "reviewer"
    elif status == "done":
        role_key = "tester"
    else:
        role_key = "orchestrator"
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_roles.py -v`
Expected: PASS (7 tests).

- [ ] **Step 5: Update existing squad tests to canonical contract**

In `tests/test_squad.py`, update assertions that encode the old vocabulary (preserve coverage, change only names):
- `test_default_squad_loadout_when_unconfigured`: `lead`→`orchestrator` (claude), `qa`→`tester` (opencode); keep builder=codex, reviewer=agy; add `self.assertEqual("codex", sq["roles"]["planner"])`.
- `test_save_and_load_squad`, `test_route_stage_maps_kanban_to_squad_roles`, `test_decide_roles_elects_available_agents_when_assignee_is_busy`, `test_route_stage_auto_balances_when_agent_busy`: replace role keys `lead`→`orchestrator`, `qa`→`tester` in the saved dicts and assertions.
- `test_cli_squad_commands`: `self.assertIn("lead", out)` → `self.assertIn("orchestrator", out)`.

- [ ] **Step 6: Run the squad suite to verify green**

Run: `python -m pytest tests/test_squad.py tests/test_roles.py -v`
Expected: PASS (all).

- [ ] **Step 7: Commit**

```bash
git add brain/squad.py tests/test_squad.py tests/test_roles.py
git commit -m "feat(roles): squad reads canonical roles + one-time legacy migration (Phase 1)"
```

---

### Task 3: Debate loop reads canonical roles, all-role eligibility

**Files:**
- Modify: `brain/debate_loop.py:69-83` (ROUND_ROLES / _ELIGIBLE)
- Test: `tests/test_debate_roles.py` (create)

**Interfaces:**
- Consumes: `const.ROLES`, `const.ROLE_DUTIES` (Task 1).
- Produces: `debate_loop.ROUND_ROLES == const.ROLE_DUTIES`; `debate_loop._ELIGIBLE[declared] == set(const.ROLES)` for every declared role (any seat may take any role).

- [ ] **Step 1: Write the failing test**

Create `tests/test_debate_roles.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_debate_roles.py -v`
Expected: FAIL — ROUND_ROLES still the old 4-role dict; `_ELIGIBLE` lacks `tester`/`orchestrator` mapping for all.

- [ ] **Step 3: Write minimal implementation**

In `brain/debate_loop.py`, replace lines 69-83 (the `ROUND_ROLES` dict and `_ELIGIBLE` dict) with:

```python
#: Roles a round can hand out — the one canonical vocabulary.
ROUND_ROLES = dict(const.ROLE_DUTIES)

#: Any live seat may self-select any canonical role; availability and
#: first-claim-wins are the only constraints (Phase 1: declared role is affinity).
_ELIGIBLE: dict[str, set[str]] = {
    declared: set(const.ROLES) for declared in set(const.AGENT_ROLES.values())
}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_debate_roles.py -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add brain/debate_loop.py tests/test_debate_roles.py
git commit -m "feat(roles): debate loop reads canonical roles, all-role eligibility (Phase 1)"
```

---

### Task 4: board.role_of and telemetry read canonical roles

**Files:**
- Modify: `brain/board.py:636-653` (role_of), `brain/telemetry.py:183` (rank_agents candidate pool)
- Test: `tests/test_roles.py` (add role_of test)

**Interfaces:**
- Consumes: `const.ROLES`, `const.AGENT_ROLES` (affinity), `squad.load_squad` canonical roles (Task 2).
- Produces: `board.role_of(agent, workspace)` returns a canonical role (squad assignment first, affinity fallback); no `lead→planner` special-case.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_roles.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_roles.py::TestRoleOf -v`
Expected: FAIL — `role_of("claude")` returns `planner` (old lead→planner bridge), not `orchestrator`.

- [ ] **Step 3: Write minimal implementation**

In `brain/board.py` `role_of`, replace the squad bridge block (lines 644-650):

```python
        if sq and sq.get("configured"):
            roles = sq.get("roles", {})
            for role_name, agent_name in roles.items():
                if resolve_agent(agent_name) == canonical:
                    return role_name
```

(Removes the `if role_name == "lead": return "planner"` special-case; canonical names return directly.)

`brain/telemetry.py:183` already iterates `const.AGENT_ROLES` (affinity) — no change needed; confirm it still resolves canonical roles via `board.role_of`. Add no code here unless a test fails.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_roles.py -v`
Expected: PASS (9 tests).

- [ ] **Step 5: Commit**

```bash
git add brain/board.py tests/test_roles.py
git commit -m "feat(roles): role_of returns canonical roles, drop lead->planner bridge (Phase 1)"
```

---

### Task 5: Full-suite green + baseline verification

**Files:**
- Test: entire `tests/` suite (no new code)

**Interfaces:**
- Consumes: all prior tasks.
- Produces: a green full suite at the recorded baseline, with no skipped/weakened tests.

- [ ] **Step 1: Run the full suite**

Run: `python -m pytest tests/ -q`
Expected: PASS, count ≥ baseline (421 passed / 1 xfailed) plus the new role tests. If any pre-existing test asserts a legacy role name not yet updated, update that assertion to the canonical contract (preserve coverage) — do not skip or delete it.

- [ ] **Step 2: Confirm no regressions in trust/topology tests**

Run: `python -m pytest tests/test_topology.py tests/test_squad.py tests/test_board.py tests/test_telemetry.py -v`
Expected: PASS.

- [ ] **Step 3: Record the measured result**

Capture the exact pass/xfail counts from Step 1 output and record them in the Phase 1 handoff (`brain claim` / session summary). Report only numbers actually run.

- [ ] **Step 4: Commit any test-contract updates**

```bash
git add tests/
git commit -m "test(roles): align remaining assertions to canonical vocabulary (Phase 1)"
```

---

## Self-Review

**Spec coverage (Phase 1 section):** canonical set + duties → Task 1; squad re-point + route_stage + migration → Task 2; debate all-role eligibility → Task 3; role_of/telemetry unified → Task 4; stay-green baseline → Task 5. All Phase 1 spec bullets covered. Phases 2–4 are intentionally out of this plan.

**Placeholder scan:** none — every code step shows exact code; every test step shows exact test code and run command.

**Type consistency:** `const.ROLES`, `const.ROLE_DUTIES`, `const.SQUAD_ROLES`, `const.DEFAULT_SQUAD_ROLES` used identically across Tasks 1–4. `debate_loop.ROUND_ROLES`/`_ELIGIBLE` names match Task 3 consumers. `route_stage` role keys match Task 2 mapping.

**Known contract change:** existing `test_squad.py` assertions encode `lead`/`qa`; Task 2 Step 5 and Task 5 update them to canonical names with identical behavioral coverage. This is an intentional contract change, not a weakening.