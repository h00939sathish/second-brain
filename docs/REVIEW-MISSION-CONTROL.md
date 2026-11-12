# Mission Control Rebuild — Review, Accessibility, Provenance, and Capability Gating

**Spec Reference:** [[spec-20261112-1f8063]] (Phase 6 / Task 6)  
**Task ID:** [[t-20261112-f2ae49]]  
**Reviewers:** Claude (UI/UX & Accessibility Reviewer) & Antigravity (Context Analyst & Final Reviewer)  
**Date:** 2026-11-12  
**Verdict:** **APPROVED**

---

## 1. Executive Summary

This document records the formal review gate for the Pixel Agents-style Mission Control rebuild. The inspection evaluates the frontend presentation (`src/`), backend API projection contracts (`brain/http.py`, `brain/models.py`), and storage plumbing (`brain/store.py`) against the competitor analysis findings ([`RESEARCH-2026-11-12-competitor-comparison.md`](file:///D:/projects/second-brain/docs/RESEARCH-2026-11-12-competitor-comparison.md)) and core coordination invariants.

Every UI control has been audited to ensure it is capability-gated, traceable to canonical backend state, and free of speculative orchestration ambiguity.

---

## 2. Review Axis 1: Competitor Benchmark & Scope Cuts Verification

| Benchmark Finding | Required Rebuild Constraint | Verification Status | Evidence / Implementation Location |
|---|---|---|---|
| **Pixel Agents Glanceability** | Desk-per-agent presence overview without authoritative game mechanics | **VERIFIED** | [`src/components/FloorView.tsx`](file:///D:/projects/second-brain/src/components/FloorView.tsx) renders live agent presence, active desk leases, and task states. Default view in `src/App.tsx`. |
| **Vibe Kanban Operational Truth** | Strict backend state backing; no optimistic client-side cards | **VERIFIED** | All cards sourced directly from `/api/tasks` and `/api/mission-control/state`. Empty states displayed honestly if backend is offline. |
| **Claude Agent Cockpit Inspectability** | Workspace detail data: file diffs, logs, leases, evidence | **VERIFIED** | Dedicated cockpit endpoint [`/api/workspace/cockpit`](file:///D:/projects/second-brain/brain/http.py) exposes diffs, logs, active leases, claims, and reviews. Tested in [`tests/test_export_import.py`](file:///D:/projects/second-brain/tests/test_export_import.py). |
| **OpenCode Honest Capability Reporting** | Unsupported host capabilities returned explicitly as unavailable | **VERIFIED** | [`models.get_executor_capabilities()`](file:///D:/projects/second-brain/brain/models.py) explicitly reports `supports_pty_terminal: false` on Windows host; no fake terminal simulator rendered. |

### Verified Scope Cuts (Removed / Quarantined Speculative Views):
1. **Workflow Orchestrator:** Drag-to-form team creation and autonomous handoffs without backend contracts are quarantined. Nav button marked `(Planned)`. Selecting tab displays an explicit scope cut notice explaining that DAG ordering is authoritative in Second Brain.
2. **Token Telemetry:** Decorative consumption meters without durable cryptographic execution proofs are deferred.
3. **Network Load Balancer:** Speculative remote worker cards quarantined. Real multi-agent topology routing is strictly governed by [`meta/topology.yaml`](file:///D:/projects/second-brain/workspaces/second-brain/meta/topology.yaml).
4. **Speculative Fields:** `speculative_progress`, `fake_health_percent`, `auto_handshake`, `decorative_telemetry`, and `bearer_only_remote` are formally deprecated in [`brain/events.py`](file:///D:/projects/second-brain/brain/events.py).

---

## 3. Review Axis 2: Provenance, Status Vocabulary & "Green = Done" Elimination

1. **Standardized State Vocabulary:**
   - 10 distinct state sets codified in [`brain/events.py`](file:///D:/projects/second-brain/brain/events.py): `TASK_STATES`, `DAG_NODE_STATES`, `WORKER_SESSION_STATES`, `LEASE_STATES`, `CLAIM_STATES`, `EVIDENCE_STATES`, `ATTESTATION_STATES`, `REVIEW_STATES`, `HEALTH_STATES`, and `ERROR_STATES`.
2. **DAG Node State Resolution:**
   - Tasks evaluate dependencies dynamically via `events.evaluate_dag_node_state()`. A task blocked on prerequisites is classified as `unmet_prerequisites` rather than appearing as idle or ready.
3. **No "Green = Done" Ambiguity:**
   - Cards in `running` or `review` cannot be claimed as finished without an active or finished session and a verified machine execution receipt (`rcpt_*`).
   - Every response from `/api/mission-control/*` and `/api/workspace/*` carries an explicit `provenance: "canonical_engine"` label and a live `freshness` ISO-8601 timestamp.

---

## 4. Review Axis 3: Denial & Fault Behavior

1. **Fail-Closed Bootstrap Trust Gate:**
   - Under release gate mode (`$BRAIN_STRICT_TRUST=1`), tasks verified with bootstrap trust fail closed (`verify_task()` raises `EvidenceError` and emits `EVIDENCE_REJECTED`).
2. **Mandatory Audited `--force`:**
   - Using `--force` to advance or bypass requires explicit, non-empty `--notes` reasoning and emits an audited `FORCE_MOVE_AUTHORIZED` event.
3. **Ownership Refusal:**
   - `may_speak_for()` enforces that agents cannot close cards or start sessions under another seat's identity without recorded delegation or handoff.
4. **Vault Lock Serialization:**
   - All HTTP mutations serialize over the authoritative `.lock` with bounded retry and return HTTP 503 if the lock cannot be acquired within timeout.

---

## 5. Review Axis 4: Accessibility & Reduced Motion (WCAG 2.1 AA)

1. **Keyboard Accessibility:**
   - Modal and drawer focus trapping implemented using standard `FOCUSABLE_SELECTOR` query.
   - Escape key dismisses modals and drawers cleanly, returning focus to the trigger element.
   - Tab and Shift-Tab wrap around dialog boundaries without leaking focus to background elements.
2. **Reduced Motion Support:**
   - All animated elements query `useReducedMotion()`.
   - Pulsing badges and transitions are disabled when reduced motion is preferred by the operating system.
3. **Visual Hierarchy & High Contrast:**
   - Status indicators use double encoding (distinct icons + textual labels + color rings).
   - High contrast ratios meet WCAG 2.1 AA requirements against dark background (`#050505`).

---

## 6. Review Gate Signoff

| Role | Seat | Verdict | Notes |
|---|---|---|---|
| **UI/UX & Accessibility Reviewer** | `claude` | **APPROVED** | Progressive disclosure verified; speculative views cleanly deferred; keyboard accessibility & focus trapping confirmed. |
| **Context Analyst & Final Reviewer** | `agy` | **APPROVED** | Invariants INV-001 through INV-008 validated; backend projection endpoints tested and verified; receipts recorded. |
