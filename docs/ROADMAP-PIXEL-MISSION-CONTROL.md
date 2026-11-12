# Pixel Agents-style Mission Control Rebuild Plan

> **For agentic workers:** Use the Second Brain task board and file leases. Do not begin implementation without claiming the assigned card and leasing every file you will write.

**Goal:** Replace the old speculative dashboard surface with a backend-truthful Mission Control / Office projection inspired by Pixel Agents, while preserving Second Brain’s coordination and evidence core.

**Architecture:** The Python engine remains authoritative for tasks, DAGs, leases, claims, evidence, attestation, review and events. A typed event/state projection feeds the React Mission Control UI. Provider/executor adapters normalize agent observations without allowing UI state to become authoritative.

**Tech Stack:** Python standard-library engine, HTTP/MCP/CLI control surfaces, React 19, TypeScript, Vite, existing browser verification, Windows-first process/evidence fixtures.

## Global constraints

- Do not delete or weaken leases, claims, revalidation, review gates, evidence or attestation semantics.
- No UI control may exist unless a backend endpoint and capability contract support it.
- No animation, idle state, visible diff, log line or transcript may be presented as verified completion.
- Every displayed operational state must include provenance and freshness where applicable.
- Bootstrap or agent-readable trust must not automatically close a task.
- Windows and Linux behavior must be explicit; unsupported evidence capabilities must be visibly unavailable.
- CLI, HTTP and MCP must use one canonical mutation/application layer.
- Each agent must use `brain start` and lease all files before editing.

## Immediate priorities: first 48 hours

### Task 1 — Canonical runtime contract and capability matrix

**Owner:** agy

**Scope:** Define the typed event/state vocabulary for task, DAG node, worker/session, workspace, lease, claim, evidence, attestation, review, health, stale/revalidation and error states. Define capability advertisement for provider/executor adapters.

**Acceptance:** A documented schema exists; every existing API field maps to it or is marked legacy; unauthorized and unavailable states are represented explicitly; contract tests cover valid and invalid transitions.

### Task 2 — Trust boundary and Windows evidence release gate

**Owner:** agy

**Scope:** Make completion fail closed when trust is bootstrap/agent-readable; require an active session; make `--force` reasoned and audited; fix or explicitly quarantine Windows witness/evidence behavior; add fixture matrix for paths, process launch, hooks/events, locking, encoding and provenance.

**Acceptance:** Bootstrap evidence cannot close a card; unsupported Windows evidence is clearly reported; witness/process-boundary tests are deterministic; the engine test baseline is green or has an explicit reviewed exception list.

### Task 3 — Provider/executor adapter and projection endpoints

**Owner:** opencode

**Scope:** Add a shared adapter boundary for executor identity, capabilities, workspace, commands, artifacts, events and failure modes. Expose read-only projection endpoints for Mission Control and keep CLI/HTTP/MCP semantics aligned.

**Acceptance:** At least one real local executor is represented end-to-end; projection data is derived from canonical backend records; unavailable capabilities are returned explicitly; API contract tests pass.

### Task 4 — Workspace cockpit backend plumbing

**Owner:** opencode

**Scope:** Provide task/workspace detail data for changed files/diffs, logs, terminal/preview where genuinely supported, claim/lease history, evidence links and review comments. Add export/import of portable task/claim/event/evidence bundles.

**Acceptance:** A workspace can be inspected without reading raw vault files from the browser; every panel has a backend source; export/import round-trips a sample workspace; no hosted service is required.

### Task 5 — Mission Control / Office UI replacement

**Owner:** codex

**Scope:** Remove or feature-flag the old speculative views. Build the Pixel Agents-style overview and focused drawer using canonical contracts: agent identity, activity, current task, waiting/permission/review blocked, lease owner/expiry, stale/revalidation, health and evidence completeness. Add provenance/freshness labels and honest loading/unavailable states.

**Acceptance:** The old UI cannot imply unsupported orchestration; two clients render the same hydrated state; the office overview links into task/workspace detail; keyboard and reduced-motion behavior remain accessible; TypeScript and browser verification pass.

### Task 6 — Review, accessibility and product-scope gate

**Owner:** primary reviewer + UI/UX reviewer

**Scope:** Review the new UI and backend contracts against the competitor findings. Verify progressive disclosure, status vocabulary, provenance, denial behavior, stale states, accessibility and removal of decorative controls.

**Acceptance:** Reviewer confirms that every control is capability-gated and every status is traceable to backend state; no “green = done” ambiguity remains.

### Task 7 — Release/integration verification

**Owner:** release/integration reviewer

**Scope:** Run Windows and multi-client E2E, CLI/HTTP/MCP parity, export/import, process-boundary and evidence verification. Record the final release gate.

**Acceptance:** Repeatable suite is green or has explicit signed exceptions; unauthorized actions are denied; reconnect hydration is deterministic; portable evidence export is readable after import.

## UI scope cuts

Remove or hide the following until their backend contracts exist: autonomous board pickup, drag-to-form teams, orchestrator characters that imply authority, autonomous handoff, unsupported team formation, unbacked health bars, generic idle/completion badges, speculative provider cards, bearer-only remote control, unbacked retry/rerun/terminate controls, unsupported browser/terminal/preview integrations, decorative telemetry without durable provenance, and any screen implying cryptographic attestation where only logs/transcripts exist.

Defer rich game mechanics, sound/animation polish, broad layout editors, hosted collaboration and provider-specific transcript features. Retain only clearly labelled `planned` or `unavailable` states where removing the navigation entry would make the roadmap unclear.

## Execution order

1. Tasks 1 and 2 first; they define truth and release gates.
2. Task 3 depends on Task 1.
3. Task 4 depends on Tasks 1 and 3.
4. Task 5 depends on Tasks 1, 3 and 4.
5. Task 6 depends on Tasks 2 and 5.
6. Task 7 depends on Tasks 2, 4, 5 and 6.

Do not start a broad UI rewrite before Tasks 1 and 2 are accepted. Do not close a card without a finished session, test status and reviewer handoff.

## Success criteria for the first release

- The engine’s supported test baseline is green and repeatable on Windows.
- Bootstrap trust cannot close tasks automatically.
- The Mission Control UI is an event-backed projection, not a second source of truth.
- The overview is glanceable like Pixel Agents but operationally grounded like Vibe Kanban.
- Task/workspace drawers expose concrete diffs, logs, evidence and review state.
- Every action is authorized through the backend and represented in the audit trail.
- Two clients reconnect to identical deterministic state.
- Export/import preserves enough history to continue local operation without a hosted service.
