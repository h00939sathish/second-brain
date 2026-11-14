# Pixel Office — Animated Backend-Truthful Floor

**Phase:** Pixel Office (new feature phase)
**Project:** `pixel-office`
**Prerequisite:** Mission Control Phase 3 complete; P0 presence API (`/api/agents`) and P1 FloorView landed.
**Coordinator:** qoder (context analyst / final reviewer). **Builder:** opencode (single serialized builder run).
**Renderer decision (user-approved):** CSS sprite-sheets + static tilemap. No new rendering dependency.

## Objective

Replace the current card-grid Office Overview (`FloorView.tsx`) with an animated, top-down
pixel office in the spirit of `pixel-agents-hq/pixel-agents`: little pixel characters seated at
desks and a lounge, each driven by **real backend presence**. The office is
a glanceable projection of the same canonical state the focused cockpit already shows — it is not
a second source of truth and it never implies completion, attestation, or activity the backend has
not recorded.

This is a frontend-only feature. The Python engine and canonical event projection remain
authoritative. No new backend activity contract is introduced in v1.

## Authorized scope override

The active `pixel-ui-optimization` phase (`docs/ROADMAP-PIXEL-UI-OPTIMIZATION-PHASE.md`) defers
"rich game mechanics, sound/animation polish" and instructs P3 to "keep the Office metaphor
visually calm rather than adding animation." **The operator explicitly opened this new feature
phase and approved a full animated office**, overriding that cut for the Floor surface only.
This override is recorded here so the builder and reviewer treat the animation as authorized, not
as a violation of the optimization invariants. Everything else in the optimization invariants
(truth labels, capability gating, accessibility, no fabricated state) still applies in full.

## Non-negotiable invariants

- The Python engine and canonical event projection remain authoritative. The office reads presence;
  it does not invent it.
- The UI must not fabricate task, agent, health, completion, evidence, or lease state. A pose is a
  projection of a recorded status, never a claim of verified work.
- Every control remains capability-gated and backend-authorized. Clicking a character opens the
  existing cockpit drawer; it triggers no new mutation.
- Preserve the `observed`, `verified`, `blocked`, `stale`, `simulated`, and `unavailable` labels.
- Preserve keyboard navigation, reduced-motion behavior, focus restoration, and accessible names.
- The Office/Floor view stays optional; the focused cockpit remains the operational source for detail.
- No broad dependency or rendering-library migration. CSS sprites only; no canvas/WebGL engine, no
  new npm runtime dependency.
- Status must be understandable without color alone (shape + label + icon).
- The builder claims its own card, leases every file it writes, records tests, and hands off through
  Second Brain. Red-tests-first; acceptance is behavioural (measured / in-browser / receipt-backed).

## Architecture and components

New module `src/components/floor/` (extracted rather than growing the ~900-line `FloorView.tsx`):

- `presenceToPose.ts` — **pure** mapper. Input: one `AgentPresence` (`src/types.ts:261`) plus a
  freshness signal derived from `lastEventAt`. Output: a pose descriptor `{ pose, animationClass,
  region, badge, ariaLabel }`. No side effects, no DOM, no randomness. Unit-tested.
- `officeLayout.ts` — **pure** mapper. Input: `AgentPresence[]` and a display limit. Output:
  deterministic desk/room positions and region assignments (desks, lounge).
  Stable ordering so two clients render the same layout. Unit-tested.
- `PixelAgent.tsx` — one focusable sprite character: a `<button>` with an `aria-label`, a visible
  provenance/freshness label, a status badge that does not rely on color alone, and a CSS
  sprite-sheet pose. Memoized; re-renders only when its presence slice changes.
- `PixelOffice.tsx` — the static tilemap (floor, walls, desks, lounge) plus positioned
  `PixelAgent`s and bounded, state-driven movement between regions.

`FloorView.tsx` swaps the desk-grid for `<PixelOffice>` and **keeps** the existing filters, search,
"Show More" pagination, and cockpit-drawer wiring. The presence hook (`useMissionControlState` /
`/api/agents`) is unchanged; the office consumes the same batched presence the cockpit does.

Assets live in `src/assets/office/`: original, MIT-safe pixel sprite sheets (one sheet per pose,
frames laid out horizontally for `steps()` animation) and a static tilemap. Assets are produced by a
committed deterministic generator `scripts/gen-office-assets.mjs` (Node built-in `zlib` PNG encoder,
no new dependency) from inline pixel-frame matrices, so the art is original, reproducible, and
reviewable. The generator is run once and its output committed; it is not a runtime dependency.

## Truthful status → pose mapping

`AgentPresenceStatus` is `running | blocked | review | idle | stale` (`src/types.ts`). Mapping:

| Status   | Pose / animation            | Region        | Extra signal                                   |
|----------|-----------------------------|---------------|------------------------------------------------|
| running  | typing loop                 | assigned desk | activity spark (accompanies backend `running`)  |
| review   | reading pose                | assigned desk | review badge                                    |
| blocked  | waiting pose                | assigned desk | permission/blocked indicator (not color alone)  |
| idle     | idle loop                   | lounge        | idle badge                                      |
| stale    | greyed **static** pose      | last region   | explicit `stale` label; no animation            |

- `status` is consumed **verbatim from the backend presence**; the office never recomputes or
  reclassifies it (no client-side staleness window). `stale` means the backend said `stale`.
- `lastEventAt` drives only the relative-time label (e.g. "2m ago"); it never reclassifies status,
  and the office never invents a heartbeat.
- An agent with no presence record, or an unavailable projection, renders an honest
  `unavailable`/empty state — never a fabricated idle character.
- `simulated` presence (if the backend ever labels it) keeps its `simulated` label and is visually
  distinct from observed presence.

## Movement rules

Movement is **state-driven only**, never random wandering. v1 regions are the **desks** and the
**lounge** — the two regions backend `AgentPresence.status` can truthfully drive:

- `running`/`review`/`blocked` → seated at the assigned desk.
- `idle` → moves to the lounge.
- `stale` → static in its last region.

Transitions are bounded CSS transitions between fixed region anchors. No free pathfinding, no
collision physics, no autonomous roaming. Movement never implies task completion or progress.

**Deliberation room (deferred).** `AgentPresence` (`src/types.ts:261`) carries no deliberation field,
so v1 cannot truthfully place a character in a deliberation room. The room is a follow-up phase that
consumes the existing deliberation-presence endpoint; it is not rendered as a decorative empty region
in v1.

## Accessibility

- Characters are real DOM `<button>`s (not canvas): tabbable, arrow-key navigable within the office,
  visible focus rings, and descriptive `aria-label`s (name, code, status, current task).
- `prefers-reduced-motion: reduce` → all sprite loops and movement collapse to static poses; the
  office remains fully readable and navigable.
- Status is conveyed by shape + label + icon, not color alone.
- A polite live-region announces presence changes (e.g. "agy now blocked") without spamming on every
  batched tick.
- Clicking/activating a character opens the cockpit drawer and restores focus on close, matching the
  existing Floor behavior.

## Performance

- CSS `steps()` sprite animation runs on the compositor; no per-frame JS.
- `PixelAgent` is memoized; the office re-renders only on presence change (P2 batching is preserved).
- Display is paginated: at most `displayLimit` (≤ 48) characters animate at once; "Show More" reveals
  the rest. A 100+ presence fixture must stay responsive.
- No new rendering dependency; no full-app rerender when one presence event arrives.

## Honest states

Empty (no agents), loading (projection hydrating), unavailable (backend offline), and stale
(backend-provided `stale` status) each render an explicit, labelled state. None of these is
disguised as a live, verified, or completed office.

## Execution DAG

Single serialized builder run (opencode). Each phase claims its card, leases its files, and records
red-first tests before implementation.

- **O1 — Assets + pure mappers.** `scripts/gen-office-assets.mjs` → `src/assets/office/` sprite sheets
  + tilemap; `presenceToPose.ts` and `officeLayout.ts` with failing unit tests written first.
  *Done when:* mappers are pure and unit-tested (status→pose, freshness, deterministic layout,
  display limit); assets generate reproducibly; `npm run lint` clean.
- **O2 — Pixel rendering.** `PixelAgent.tsx` + `PixelOffice.tsx`: CSS sprite poses, static tilemap,
  bounded state-driven movement, memoization, pagination, reduced-motion, keyboard/aria, live-region.
  *Done when:* browser checks show correct pose per status, reduced-motion static, keyboard focus and
  activation; no new runtime dependency.
- **O3 — Floor integration.** `FloorView.tsx` swaps desk-grid → `PixelOffice`, keeping filters, search,
  "Show More", and cockpit drawer; honest empty/loading/unavailable/stale states wired.
  *Done when:* two clients render the same hydrated office; clicking a character opens the cockpit;
  truth labels preserved; backend projection tests untouched.
- **O4 — Verification + release gate.** Playwright behavioural suite, `npm run lint` + `npm run build`,
  100+ presence perf check, visual-regression pack under workspace logs; reviewer handoff.
  *Done when:* behavioural checks pass with recorded evidence; no P0/P1 regression; release report
  signed by the reviewer.

## Testing and verification

- Pure-mapper unit tests (red-first): every status→pose, freshness spark, stale static, deterministic
  layout, display-limit pagination.
- Playwright (behavioural, in-browser): office renders; character count equals presence count;
  status→pose class correct; reduced-motion → static; keyboard focus + activation opens cockpit;
  empty/unavailable/stale states labelled.
- `npm run lint` (tsc --noEmit) and `npm run build` green. **Lint before build** — the black-screen
  class of bug (undefined identifier shipping through esbuild) is caught by lint, not build.
- Backend projection/evidence/SSE tests remain green and untouched.
- Visual-regression pack stored under workspace logs.

## Explicitly out of scope (v1)

No free pathfinding or collision physics; no sound; no game mechanics or idle/completion badges that
imply attestation; no drag-to-form teams or autonomous orchestration; no layout editor; no new backend
activity contract; no canvas/WebGL rendering engine; no new npm runtime dependency; no provider
transcript adapters. Do not remove backend truth labels to make the office look cleaner.

## Exit criteria

1. The Floor renders an animated pixel office driven by real presence, with truthful status→pose mapping.
2. No stale, simulated, or unavailable state is misrepresented as live or verified.
3. Keyboard, reduced-motion, focus restoration, and accessible names are preserved; status is not color-alone.
4. Two clients reconnect to the same deterministic office; 100+ presence stays responsive.
5. `npm run lint`, `npm run build`, mapper unit tests, Playwright behavioural checks, and untouched
   backend projection tests pass with recorded evidence.
6. The reviewer signs the release report; any skipped check has a reason and owner.