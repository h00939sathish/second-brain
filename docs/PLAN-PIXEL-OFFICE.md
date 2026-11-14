# Pixel Office Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. **Executor here is the opencode builder seat via the Second Brain queue (one serialized run per card); qoder coordinates and reviews. Claim the card and lease every file before editing.**

**Goal:** Replace the FloorView card-grid with an animated, backend-truthful top-down pixel office driven by real `/api/agents` presence, using CSS sprite-sheets and a static tilemap.

**Architecture:** Frontend-only. Two pure mappers (`presenceToPose`, `officeLayout`) turn `AgentPresence[]` into pose descriptors and deterministic desk/lounge slots; memoized `PixelAgent` sprites render on a static `PixelOffice` tilemap with bounded, state-driven movement. FloorView keeps its filters/search/pagination/cockpit drawer and swaps the grid for `<PixelOffice>`.

**Tech Stack:** React 19, TypeScript, Vite 6, Tailwind 4, CSS `steps()` sprite animation. Tests: Node 24 built-in `node:test` + existing `tsx` devDep (no new dependency). Behavioural checks: Playwright.

**Spec:** `docs/ROADMAP-PIXEL-OFFICE.md` · brain spec `spec-20261114-6da8ab` (project `pixel-office`).

## Global Constraints

- Backend presence is authoritative. Consume `AgentPresence.status` **verbatim**; never recompute staleness or invent activity. `lastEventAt` drives only the relative-time label.
- No new npm **runtime** dependency; no canvas/WebGL engine. CSS sprites only. (`node:test`/`tsx` for tests are existing devDeps.)
- Status conveyed by shape + label + icon, never color alone.
- Characters are real DOM `<button>`s: tabbable, arrow-navigable, visible focus rings, descriptive `aria-label`s.
- `prefers-reduced-motion: reduce` → all loops/movement collapse to static poses; office stays readable/navigable.
- At most `displayLimit` (≤ 48) characters animate; "Show More" reveals the rest. 100+ presence stays responsive.
- Preserve `observed/verified/blocked/stale/simulated/unavailable` labels. Empty/loading/unavailable/stale render explicit labelled states.
- Movement is state-driven only (desk ↔ lounge). No random wandering, no pathfinding. v1 has **no deliberation room** (deferred — no presence signal).
- Clicking a character opens the existing cockpit drawer; no new mutation. Focus restores on close.
- Red-tests-first: write the failing test, watch it fail, implement minimally, watch it pass. `npm run lint` (tsc --noEmit) **before** `npm run build`.
- Do not weaken/skip backend tests. Backend projection/evidence/SSE suites stay green and untouched.

## File Structure

| File | Responsibility |
|------|----------------|
| `scripts/gen-office-assets.mjs` | Deterministic generator (Node `zlib` PNG encoder) → original sprite sheets + tilemap. Run once; output committed. |
| `src/assets/office/*.png` | Generated sprite sheets (one per pose, frames horizontal) + static tilemap. |
| `src/components/floor/presenceToPose.ts` | Pure: one `AgentPresence` → `PoseDescriptor`. No DOM/side effects/randomness. |
| `src/components/floor/officeLayout.ts` | Pure: `AgentPresence[]` + limit → deterministic `DeskSlot[]` + overflow. |
| `src/components/floor/PixelAgent.tsx` | Memoized focusable sprite `<button>` + badge + aria-label. |
| `src/components/floor/PixelOffice.tsx` | Static tilemap + positioned `PixelAgent`s + bounded movement + live-region. |
| `src/components/floor/pixel-office.css` | Sprite `steps()` keyframes, tilemap, focus rings, reduced-motion overrides. |
| `src/components/FloorView.tsx` | Swap desk-grid → `<PixelOffice>`; keep filters/search/Show More/cockpit. |
| `tests/floor/presenceToPose.test.ts` | node:test unit tests for the pose mapper. |
| `tests/floor/officeLayout.test.ts` | node:test unit tests for the layout mapper. |

**Test command (verified working on this host, Node v24.13.1):**
`node --import tsx --test tests/floor/presenceToPose.test.ts tests/floor/officeLayout.test.ts`

## Interfaces (exact contracts between tasks)

```ts
// presenceToPose.ts
import type { AgentPresence } from '../../types';
export type Pose = 'typing' | 'reading' | 'waiting' | 'idle' | 'stale';
export type Region = 'desk' | 'lounge';
export interface PoseDescriptor {
  pose: Pose;
  animationClass: string; // 'pixel-anim-typing' | ... | 'pixel-static'
  region: Region;
  badge: string;          // 'RUNNING' | 'REVIEW' | 'BLOCKED' | 'IDLE' | 'STALE'
  ariaLabel: string;      // "<name> (<code>), <status>[, task: <title>]"
  static: boolean;        // true for stale (and when reducedMotion forces static)
}
export function presenceToPose(p: AgentPresence): PoseDescriptor;

// officeLayout.ts
import type { AgentPresence } from '../../types';
import type { Region } from './presenceToPose';
export interface DeskSlot { agentKey: string; region: Region; index: number; }
export interface OfficeLayout { slots: DeskSlot[]; overflow: number; }
export function officeLayout(agents: AgentPresence[], displayLimit: number): OfficeLayout;
// agentKey = `${p.workspace}:${p.id}`. Stable sort by agentKey. First displayLimit get slots;
// index = ordinal within region. overflow = max(0, agents.length - displayLimit).

// PixelAgent.tsx
export interface PixelAgentProps {
  presence: AgentPresence;
  descriptor: PoseDescriptor;
  slot: DeskSlot;
  reducedMotion: boolean;
  onSelect: (agentKey: string, el: HTMLElement) => void;
}
export const PixelAgent: React.FC<PixelAgentProps>; // React.memo

// PixelOffice.tsx
export interface PixelOfficeProps {
  agents: AgentPresence[];
  displayLimit: number;
  reducedMotion: boolean;
  onSelect: (agentKey: string, el: HTMLElement) => void;
}
export const PixelOffice: React.FC<PixelOfficeProps>;
```

Status→pose table (authoritative): running→typing/desk, review→reading/desk, blocked→waiting/desk, idle→idle/lounge, stale→stale/desk(static). `animationClass` for stale is `pixel-static`.

---

### Task O1: Assets + pure mappers

**Files:**
- Create: `scripts/gen-office-assets.mjs`, `src/assets/office/*.png`, `src/components/floor/presenceToPose.ts`, `src/components/floor/officeLayout.ts`
- Test: `tests/floor/presenceToPose.test.ts`, `tests/floor/officeLayout.test.ts`

**Interfaces:** Consumes `AgentPresence`/`AgentPresenceStatus` from `src/types.ts:232,261`. Produces `presenceToPose`, `officeLayout`, `PoseDescriptor`, `DeskSlot`, `OfficeLayout` (signatures above) for O2/O3.

- [ ] **Step 1: Write failing pose-mapper tests** (`tests/floor/presenceToPose.test.ts`)

```ts
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { presenceToPose } from '../../src/components/floor/presenceToPose';
import type { AgentPresence } from '../../src/types';

function agent(status: AgentPresence['status'], over: Partial<AgentPresence> = {}): AgentPresence {
  return {
    id: 'a1', name: 'Agy', code: 'AG', color: '#fff', workspace: 'second-brain',
    status, currentTask: null, tasks: [], leases: [], unreadCount: 0,
    lastEventAt: '2026-11-14T13:00:00Z', sessions: [], messages: [], ...over,
  } as AgentPresence;
}

test('running -> typing at desk, animated', () => {
  const d = presenceToPose(agent('running'));
  assert.equal(d.pose, 'typing');
  assert.equal(d.region, 'desk');
  assert.equal(d.animationClass, 'pixel-anim-typing');
  assert.equal(d.static, false);
  assert.equal(d.badge, 'RUNNING');
});
test('review -> reading; blocked -> waiting; idle -> lounge', () => {
  assert.equal(presenceToPose(agent('review')).pose, 'reading');
  assert.equal(presenceToPose(agent('blocked')).pose, 'waiting');
  const idle = presenceToPose(agent('idle'));
  assert.equal(idle.pose, 'idle');
  assert.equal(idle.region, 'lounge');
});
test('stale -> static, labelled, not animated', () => {
  const d = presenceToPose(agent('stale'));
  assert.equal(d.pose, 'stale');
  assert.equal(d.static, true);
  assert.equal(d.animationClass, 'pixel-static');
  assert.equal(d.badge, 'STALE');
});
test('ariaLabel carries name, code, status and current task', () => {
  const d = presenceToPose(agent('running', { currentTask: { id: 't1', title: 'Fix bug', status: 'running', updatedAt: '' } }));
  assert.match(d.ariaLabel, /Agy/);
  assert.match(d.ariaLabel, /AG/);
  assert.match(d.ariaLabel, /running/);
  assert.match(d.ariaLabel, /Fix bug/);
});
```

- [ ] **Step 2: Run to verify failure**

Run: `node --import tsx --test tests/floor/presenceToPose.test.ts`
Expected: FAIL — cannot resolve `../../src/components/floor/presenceToPose` (module not yet created).

- [ ] **Step 3: Implement `presenceToPose.ts` minimally**

Pure switch on `p.status` returning the table above. `ariaLabel` = `` `${p.name} (${p.code}), ${p.status}` `` plus `, task: ${p.currentTask.title}` when `currentTask` is non-null. No DOM, no `Date.now()`, no randomness. `stale` sets `static:true`, `animationClass:'pixel-static'`.

- [ ] **Step 4: Run to verify pass**

Run: `node --import tsx --test tests/floor/presenceToPose.test.ts`
Expected: PASS (4 tests).

- [ ] **Step 5: Write failing layout-mapper tests** (`tests/floor/officeLayout.test.ts`)

```ts
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { officeLayout } from '../../src/components/floor/officeLayout';
import type { AgentPresence } from '../../src/types';

function agents(n: number, status: AgentPresence['status'] = 'running'): AgentPresence[] {
  return Array.from({ length: n }, (_, i) => ({
    id: `a${i}`, name: `A${i}`, code: `A${i}`, color: '#fff', workspace: 'second-brain',
    status, currentTask: null, tasks: [], leases: [], unreadCount: 0,
    lastEventAt: '', sessions: [], messages: [],
  } as AgentPresence));
}

test('deterministic: identical input yields identical layout', () => {
  const a = agents(5);
  assert.deepEqual(officeLayout(a, 48), officeLayout(a, 48));
});
test('pagination: limit 48 of 50 -> 48 slots, overflow 2', () => {
  const l = officeLayout(agents(50), 48);
  assert.equal(l.slots.length, 48);
  assert.equal(l.overflow, 2);
});
test('idle agents assigned to lounge, running to desk', () => {
  const l = officeLayout([...agents(1, 'running'), ...agents(1, 'idle')], 48);
  const regions = l.slots.map(s => s.region).sort();
  assert.deepEqual(regions, ['desk', 'lounge']);
});
test('agentKey is workspace:id and index is ordinal within region', () => {
  const l = officeLayout(agents(3, 'running'), 48);
  assert.ok(l.slots.every(s => s.agentKey.startsWith('second-brain:')));
  assert.deepEqual(l.slots.map(s => s.index), [0, 1, 2]);
});
```

- [ ] **Step 6: Run to verify failure**

Run: `node --import tsx --test tests/floor/officeLayout.test.ts`
Expected: FAIL — module not created.

- [ ] **Step 7: Implement `officeLayout.ts` minimally**

Stable-sort by `agentKey`; take first `displayLimit`; for each compute `region = presenceToPose(p).region` and `index` = count of prior slots with the same region; `overflow = max(0, agents.length - displayLimit)`. Pure, no side effects.

- [ ] **Step 8: Run to verify pass**

Run: `node --import tsx --test tests/floor/officeLayout.test.ts`
Expected: PASS (4 tests).

- [ ] **Step 9: Asset generator**

Implement `scripts/gen-office-assets.mjs`: a minimal PNG encoder using Node built-in `zlib` (deflate) + CRC32; define inline pixel-frame matrices for each pose (typing/reading/waiting/idle = 2–4 frames; stale = 1 frame) and tilemap tiles (floor/wall/desk/lounge). Emit `src/assets/office/<pose>.png` (frames laid out horizontally, fixed frame size e.g. 32×32) and `src/assets/office/tilemap.png`. Run `node scripts/gen-office-assets.mjs`; verify PNGs are valid and reproducible (re-run → byte-identical). Original art only (MIT-safe).

- [ ] **Step 10: Lint + commit**

Run: `npm run lint` (Expected: clean). Commit assets + mappers + tests with a message like `feat(floor): pixel-office presence/layout mappers + generated assets (O1)`.

---

### Task O2: Pixel rendering (PixelAgent + PixelOffice)

**Files:**
- Create: `src/components/floor/PixelAgent.tsx`, `src/components/floor/PixelOffice.tsx`, `src/components/floor/pixel-office.css`

**Interfaces:** Consumes `presenceToPose`, `officeLayout`, `PoseDescriptor`, `DeskSlot` (O1) and generated assets. Produces `PixelAgent`, `PixelOffice` (props above) for O3.

- [ ] **Step 1: `pixel-office.css`** — sprite keyframes using `steps(N)` on `background-position` (one per pose, frame width from O1); `.pixel-static` has no animation; tilemap background; visible `:focus-visible` ring; `@media (prefers-reduced-motion: reduce)` sets `animation: none` and disables movement transitions.
- [ ] **Step 2: `PixelAgent.tsx`** — `React.memo` component rendering a `<button type="button">` with `aria-label={descriptor.ariaLabel}`, a sprite `<span>` using `descriptor.animationClass` (forced static when `reducedMotion`), a status badge (label + icon, not color alone), and the relative-time label from `presence.lastEventAt`. `onClick` calls `onSelect(agentKey, e.currentTarget)`. Positioned by `slot` (region + index → tilemap anchor).
- [ ] **Step 3: `PixelOffice.tsx`** — compute `layout = officeLayout(agents, displayLimit)` (memoized on `agents`/`displayLimit`); render the static tilemap and one `PixelAgent` per slot; bounded CSS transition between desk/lounge anchors on region change; a polite `aria-live` region announcing presence status changes (debounced, not per-tick). Render explicit empty/unavailable states when `agents` is empty.
- [ ] **Step 4: Behavioural check (Playwright)** — mount the office with a fixture presence array; assert: character count equals fixture count; each status maps to the expected pose class; reduced-motion → static; Tab/Arrow moves focus; activating a character fires `onSelect`. Capture a screenshot for the regression pack.
- [ ] **Step 5: Lint + commit** — `npm run lint` clean; commit `feat(floor): pixel-agent sprite + office tilemap rendering (O2)`.

---

### Task O3: FloorView integration

**Files:**
- Modify: `src/components/FloorView.tsx` (desk-grid render block; keep filters/search/Show More/cockpit wiring)

**Interfaces:** Consumes `PixelOffice` (O2). Uses existing `handleSelectDesk` (`FloorView.tsx:139`), `displayLimit` (default 48, `:135`), `shouldReduceMotion` (`:131`), `selectedAgent`/cockpit drawer.

- [ ] **Step 1: Swap the grid** — replace the desk-card grid JSX with `<PixelOffice agents={filteredAgents} displayLimit={displayLimit} reducedMotion={shouldReduceMotion} onSelect={handleSelectDesk} />`. Keep the status filter, search, counts banner, "Show More" (increments `displayLimit`), and the cockpit drawer + focus restoration exactly as today.
- [ ] **Step 2: Honest states** — wire empty (no agents), loading (hydrating), unavailable (backend offline), stale (backend `stale` status) to explicit labelled states; never a fabricated idle character.
- [ ] **Step 3: Behavioural check (Playwright, two clients)** — two browser contexts hydrate the same office from `/api/agents`; clicking a character opens the cockpit drawer and restores focus on close; truth labels preserved; filters/search/Show More still work.
- [ ] **Step 4: Backend regression** — run the Python projection/evidence/SSE suites (`npm test`); confirm green and untouched.
- [ ] **Step 5: Lint + build + commit** — `npm run lint` then `npm run build` (both clean); commit `feat(floor): integrate pixel office into FloorView (O3)`.

---

### Task O4: Verification + release gate

**Files:**
- Create: visual-regression pack under `workspaces/second-brain/logs/` (screenshots + report)

- [ ] **Step 1: Full mapper suite** — `node --import tsx --test tests/floor/presenceToPose.test.ts tests/floor/officeLayout.test.ts` (all pass).
- [ ] **Step 2: Behavioural suite** — Playwright: office renders; count == presence; status→pose; reduced-motion static; keyboard focus + activation → cockpit; empty/unavailable/stale labelled; two-client deterministic hydration.
- [ ] **Step 3: Perf** — 100+ presence fixture stays responsive; ≤48 animate; no full-app rerender on a single presence event (React profiler or equivalent evidence).
- [ ] **Step 4: Lint + build + backend** — `npm run lint`, `npm run build`, `npm test` all green.
- [ ] **Step 5: Release report + handoff** — record measured evidence + screenshots under workspace logs; `brain end <session> --summary ... --test-status ... --target-agent qoder` (reviewer). Reviewer (qoder) verifies against the spec and signs the release decision.

---

## Self-Review

- **Spec coverage:** assets+mappers (O1), rendering+a11y+reduced-motion+pagination (O2), integration+honest states+cockpit (O3), verification+release (O4). Truthful status mapping, no-deliberation-room deferral, backend-verbatim status, no-new-runtime-dep, keyboard/focus/live-region all mapped to tasks. ✔
- **Placeholder scan:** no TBD/TODO; mapper steps carry concrete test code + expected fail/pass; rendering steps specify exact props/CSS approach + behavioural acceptance. ✔
- **Type consistency:** `PoseDescriptor`, `DeskSlot`, `OfficeLayout`, `PixelAgentProps`, `PixelOfficeProps`, `presenceToPose`, `officeLayout`, `onSelect(agentKey, el)` used identically across O1–O3. ✔