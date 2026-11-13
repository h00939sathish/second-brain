# Pixel Agents UI Optimization — Next Development Phase

**Phase:** UI Optimization and Productization
**Project:** `pixel-ui-optimization`
**Prerequisite:** Mission Control Phase 3 complete; all 17 prior Mission Control cards done.
**Coordinator:** operator seat; implementation assigned to agy, opencode, codex and Claude.

## Objective

Make the existing Pixel Agents-style Mission Control feel fast, legible, calm and trustworthy under real backend activity. This phase is optimization and refinement, not a new feature expansion. Do not reintroduce speculative orchestration, decorative completion states or unsupported controls.

## Non-negotiable invariants

- The Python engine and canonical event projection remain authoritative.
- The UI must not fabricate task, agent, health, completion, evidence or lease state.
- Every control remains capability-gated and backend-authorized.
- Preserve observed, verified, blocked, stale, simulated and unavailable labels.
- Preserve keyboard navigation, reduced-motion behavior, focus restoration and accessible names.
- Keep the Office/Floor view optional; the focused cockpit remains the operational source for detail.
- No broad dependency or rendering-library migration without a measured performance reason.
- Every task must claim its own card, lease files, record tests and hand off through Second Brain.

## Optimization targets

- First meaningful Mission Control render under 1.5 seconds on the local dev path.
- No avoidable full-app rerender when one agent/task/log event arrives.
- SSE/log-stream updates remain smooth during bursty event traffic.
- Large task/agent lists remain usable at 100+ records.
- Keyboard and screen-reader navigation remain complete.
- Mobile/narrow viewport layout is usable without hiding critical provenance or action states.
- Visual hierarchy makes running, blocked, review, stale and unavailable states distinguishable without relying on color alone.
- Build, lint, focused browser checks and backend projection tests remain green.

## Execution DAG

### P1 — Baseline and measurement

**Owner:** agy

Profile the current Floor, CockpitDrawer, Mission Control state hook and SSE/log stream under realistic event bursts. Establish a baseline for render time, event-to-paint latency, memory growth, list scaling and accessibility violations. Record a small repeatable benchmark fixture; do not optimize from intuition alone.

**Done when:** baseline metrics and a repeatable measurement command are recorded; bottlenecks are ranked; no behavior changes are introduced without evidence.

### P2 — Projection and stream efficiency

**Owner:** opencode

Optimize the event/state projection boundary: batching, deduplication, snapshot hydration, reconnect handling, receipt/index reads and log-stream backpressure. Preserve deterministic state and provenance. Confirm that bursty events do not create unbounded browser updates or backend reads.

**Done when:** focused SSE/projection/log tests pass, burst fixtures show bounded update behavior, and the API contract remains backward-compatible.

### P3 — Floor rendering and interaction performance

**Owner:** codex

Optimize FloorView, CockpitDrawer and high-frequency state consumers. Stabilize callbacks and derived data, reduce unnecessary subtree renders, virtualize or paginate only where measurements justify it, and preserve the current keyboard/focus behavior. Keep the Office metaphor visually calm rather than adding animation.

**Done when:** React profiler or equivalent evidence shows reduced rerenders; 100+ agent/task fixture remains responsive; browser checks and reduced-motion checks pass.

### P4 — Visual hierarchy and responsive design

**Owner:** Claude

Refine spacing, typography, status badges, provenance/freshness labels, empty/loading/stale states, drawer sizing, narrow viewport behavior and dark/gold contrast. Make status understandable without color alone and ensure the Pixel Agents identity remains present but subordinate to task truth.

**Done when:** desktop, tablet and narrow viewport screenshots/checks pass; all states have readable labels; no decorative state implies completion or attestation.

### P5 — Accessibility and interaction audit

**Owner:** Claude, reviewed by agy

Audit keyboard traversal, focus trapping/restoration, screen-reader labels, live-region announcements, reduced motion, modal/drawer semantics, escape behavior, error announcements and contrast. Add only targeted fixes backed by checks.

**Done when:** focused browser accessibility suite passes with zero new violations; manual checklist covers Floor, CockpitDrawer, Deliberation Room and streaming indicators.

### P6 — Release gate and visual regression pack

**Owner:** agy

Run the integrated release gate: TypeScript/lint, production build, focused Python projection/evidence/SSE/log tests, browser checks, performance benchmarks, responsive screenshots and two-client reconnect verification. Record known exceptions explicitly.

**Done when:** the phase has a signed release report; no P0/P1 regression exists; any skipped test has a reason and owner; the visual regression pack is stored under the workspace logs.

## Explicitly out of scope

Do not add new autonomous team formation, drag-to-form orchestration, game mechanics, sounds, hosted collaboration, new provider transcript adapters, generic analytics dashboards, or a rendering-library rewrite. Do not remove backend truth labels to make the UI look cleaner.

## Exit criteria

1. The UI is measurably faster under bursty events and 100+ record fixtures.
2. No stale, simulated or unavailable state is misrepresented as live or verified.
3. The Floor, CockpitDrawer and Deliberation Room remain accessible and responsive.
4. SSE/log streams reconnect deterministically without duplicate or unbounded updates.
5. `npm.cmd run lint`, `npm.cmd run build`, focused Python suites and browser checks pass.
6. Agy records the release decision and a follow-up backlog for any non-blocking polish.
