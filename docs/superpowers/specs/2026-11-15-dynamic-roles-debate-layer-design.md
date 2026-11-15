# Dynamic Roles + Debate Layer — Design

Date: 2026-11-15
Status: Approved design (pending spec review)
Builder: opencode · Reviewer: qoder · Orchestrator: operator

## Objective

Let every live agent take any role (orchestrator, planner, builder, reviewer,
tester) and, for hard tasks, debate with each other to decide those roles among
themselves before execution — without dissolving the human-signed trust boundary.

Roughly 80% of the machinery already exists but is disconnected: a self-selecting
debate loop (`debate_loop.py`), a deliberation room + gate (`deliberation.py`,
INV-008), and dynamic squad roles (`squad.py`). This design wires them into one
pipeline and adds a new positive routing authority that the existing gate accepts.

## Locked decisions (operator-approved 2026-11-15)

1. **Debate proposes, gate still enforces.** Dynamic roles ride on top of the
   signed topology as scoped, logged grants. Nothing silently bypasses
   human-approved policy.
2. **Auto-trigger on task hardness.** Reuse `board.complexity` (threshold 3 +
   `COMPLEX_KEYWORDS`). Hard cards debate before execution; easy cards dispatch
   directly, unchanged.
3. **One canonical, extensible role set** shared by debate, squad, and the gate.
4. **Operator pre-approves the grant policy once.** A signed `council_grants`
   topology block authorizes AUTHORIZED council decisions to mint scoped,
   single-use, logged mandates. The human approves the rule, not each task.

Implementation shape: **Approach A** (reuse existing plumbing; new grant kind;
one `can_route` branch), built in **4 dependent phases**.

## Architecture spine

```
card created
   │
   ▼
board.complexity(title+brief)  ── score < threshold ──►  dispatch directly (unchanged)
   │ score ≥ threshold  (HARD)
   ▼
deliberation.open_room(mode=council)        ← reuses INV-008 room
   │
   ▼
debate_loop.run_for_task()  ── live agents self-select roles from the canonical set,
   │                           argue turns; turns mirrored into the room as messages
   ▼
election turn  ── first-claim-wins, availability-constrained → elected_roles
   │
   ▼
deliberation.adjudicate()  ── zero unresolved blocking objections + participant quorum
   │                          + role quorum (builder & reviewer elected)
   │                          → decision.json { AUTHORIZED, elected_roles, agreed_plan,
   │                            authorized_files }  → witness-attested
   ▼
witness mints council-mandates  ── one signed, single-use, expiring grant per
   │                               (seat, role, task, route), under signed council_grants policy
   ▼
can_route(source, target, task)  ── static edge OR a live mandate for this exact tuple
   │
   ▼
dispatch elected builder (burns mandate once)  →  review gate  →  done
```

## Invariants (must hold throughout)

- **INV-A — Signed floor.** The static signed topology remains the floor. A mandate
  only *adds* a route for one task; it never deletes or overrides a signed edge.
- **INV-B — Grant guarantees.** Every council-mandate is witness-signed, seat-bound,
  single-use (burned on dispatch), expiring, and logged — identical guarantees to
  today's bypass grants, new kind `council-mandate`.
- **INV-C — No self-authorization.** No mandate exists without an AUTHORIZED,
  witness-attested decision *and* the operator-signed `council_grants` policy.
  Agents cannot forge an attested decision; the witness enforces policy per-mint.
- **INV-D — Honest failure.** A blocked debate or absent policy refuses dispatch
  with a reason; it never falls back to silent direct dispatch.
- **INV-E — Stay green.** Existing pytest baseline (421 passed / 1 xfailed) must not
  regress. New checks are red-first and proven able to fail.

## Canonical role set (Phase 1)

`const.ROLES = ("orchestrator", "planner", "builder", "reviewer", "tester")`

- `orchestrator` absorbs squad `lead` (chairs/routes).
- `tester` absorbs squad `qa` (writes/runs tests, verifies).
- `planner`, `builder`, `reviewer` carry over.

`const.ROLE_DUTIES` holds the debate duty text per role (moved from
`debate_loop.ROUND_ROLES`, extended with `tester`). `AGENT_ROLES` is demoted to a
**default affinity** (starting suggestion), never a hard constraint.

## Phase 1 — Role unification

One vocabulary read by every module.

- `const.py`: add `ROLES`, `ROLE_DUTIES`; re-point `SQUAD_ROLES`/`DEFAULT_SQUAD_ROLES`
  at `ROLES`; keep `AGENT_ROLES` as affinity.
- `squad.py`: iterate `const.ROLES`; `route_stage` maps `planning→orchestrator`,
  `running→builder`, `review→reviewer`, `done→tester`. Logic unchanged.
- `debate_loop.py`: `ROUND_ROLES`/`_ELIGIBLE` read `const.ROLES`; eligibility becomes
  **all roles for every live seat**; availability + first-claim-wins still constrain.
- `board.role_of`: read unified squad roles, drop `lead→planner` special-case, fall
  back to affinity.
- `telemetry.rank_agents`: read the unified set.
- **Migration (one-time):** rewrite `meta/squad.yaml` `lead→orchestrator`, `qa→tester`;
  normalize old names on read once, then rewrite canonical. Not a permanent shim.

Tests (red-first): every module reads the same `ROLES`; migrated squad.yaml loads;
any seat electable to any role; `route_stage` maps each stage. No debate/grant/dispatch
change in this phase.

## Phase 2 — Debate → decision → elected roles

Connect the debate loop to the room; produce a decision naming who does what.

- **Debate roles** (per-round, advisory) vs **execution roles** (final assignment).
- `deliberation.open_room`: participants = live available seats from the real
  liveness probe, not a hardcoded list.
- New `debate_loop.run_for_task(task_id)`: runs the loop, mirrors each turn into the
  room as `PROPOSAL`/`OBJECTION`/`ACKNOWLEDGEMENT` messages.
- **Election turn** after the rounds: each live seat claims one execution role,
  first-claim-wins, availability-constrained → `elected_roles`.
- `deliberation.adjudicate`: add **role quorum** (builder & reviewer elected, else
  BLOCKED); keep existing objection + participant gates; `decision.json` gains
  `elected_roles`.

Error handling: too few live seats → BLOCKED; busy seat excluded from election;
unresolved blocking objection → no decision, no election. Invoked manually via
`brain deliberate` (auto-trigger is Phase 4).

Tests (red-first): decision contains `elected_roles`; adjudicate blocks when builder
or reviewer unelected; turns appear as room messages; busy seats excluded.

## Phase 3 — Council-mandate authority (trust-critical)

Turn an AUTHORIZED decision into scoped routing authority `can_route` accepts.

Cryptographic chain:
```
operator signs council_grants policy (once, pinned)
  → witness attests AUTHORIZED decision (decision_id + elected_roles + task + files)
  → witness mints council-mandates from that attested decision (non-interactive, gated)
  → can_route accepts a live mandate for the exact (seat, role, task, route)
  → dispatch burns it (single-use)
```

- **New grant kind `council-mandate`** (`grants.py`): bound to
  `(seat, role, task_id, route, workspace)`, `decision_id`, `expires`, witness
  signature. Positive authority, not a bypass of a denial. Reuses single-use /
  expiring / logged machinery.
- **Witness `mint-council-mandate` verb**: mints only when decision is AUTHORIZED +
  attested, signed policy permits it, and role/scope/TTL/count bounds hold. Safe to
  expose non-interactively because inputs are cryptographically gated.
- **Attestation anchor**: adjudicate gets the AUTHORIZED decision witness-attested.
  This is what makes the chain non-forgeable.
- **Burn-on-dispatch**: `can_route` validates a mandate without spending; the burn
  happens once at actual dispatch (differs from bypass, which burns on check).
- **`can_route` branch**: after static edges, accept a live, attested, unspent
  mandate matching the exact tuple; never override a signed edge.
- **`council_grants` policy block** (topology.yaml): allowed roles, max TTL, max
  mandates per decision. Absent → no mint, ever.

Tests (red-first): mandate accepted only for exact scope; expired/spent/forged/
tampered-decision denied; no policy → no mint; `can_route` doesn't burn, dispatch
burns once; cross-task/cross-route replay denied.

## Phase 4 — Auto-trigger dispatch

Hard cards debate-then-dispatch automatically; easy cards unchanged.

- Trigger at dispatch entry and `daemon.auto_cycle`: `board.complexity(title+brief)`.
  Easy → direct dispatch (unchanged). Hard → open room → debate → adjudicate → mint
  mandates → dispatch elected builder. `risk=high/critical` widens the council.
- **Idempotency**: re-dispatch reuses an AUTHORIZED decision + live mandates; re-mints
  only if spent/expired. No piled-up debates or sessions.
- **Honest failure**: blocked debate → dispatch returns blocked, card stays
  coordinating/blocked, no direct fallback. Absent policy → refuse with reason.

Tests (red-first): hard card opens room → debates → dispatches elected builder; easy
path unchanged; blocked debate → no dispatch; re-dispatch reuses decision; absent
policy → honest refusal; mandate burned exactly once.

## Build order & decomposition

Phases are dependent and shipped in order: **1 → 2 → 3 → 4**. Each is independently
testable; Phase 3 is trust-sensitive and gets the strictest review. One design (this
doc); the implementation plan is phased. Each phase: red-first tests → build →
review → close, before the next begins.

## Out of scope

- Dissolving or weakening the signed topology gate (explicitly rejected).
- Per-task human approval of grants (operator chose pre-approved policy).
- Config-defined roles (`roles.yaml`) — rejected in favor of one canonical set.
- Deliberation-room *visual* movement in the Pixel Office (separate, deferred).

## Exit criteria

- All four phases built, each with red-first tests proven to fail before passing.
- Full pytest suite green at baseline; no skipped/weakened tests.
- A hard card demonstrably debates, elects roles, mints scoped mandates, and
  dispatches the elected builder; an easy card dispatches directly.
- A forged/expired/spent/cross-scope mandate is denied; absent policy refuses mint.
- Behaviour verified in a real run (receipt-backed), not merely type-checked.