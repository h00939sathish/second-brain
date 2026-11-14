# Event Model & Append-Only Log Specification

**Document Version:** 1.0.0  
**Authority:** Local Agent Control Plane  
**Governing Invariant:** INV-005 (Canonical Append-Only Event Logging)

---

## 1. Architectural Role

The event stream is the **canonical timeline and source of truth** for the Local Agent Control Plane. 

* **The Event Log is History:** It records immutable facts about what was proposed, authorized, observed, and recorded.
* **Markdown Files are Projections:** Files in `tasks/`, `claims/`, and `sessions/` are convenient, human-readable materialized views projected from the event stream. If a markdown file is corrupted or desynchronized, it can be recomputed deterministically from the event stream.

---

## 2. Event Schema (v1)

Every event is serialized as a single-line JSON object within `workspaces/<workspace>/events/YYYY-MM-DD.jsonl`:

```json
{
  "event_id": "evt_20260922_000184",
  "sequence": 184,
  "timestamp": "2026-09-22T14:02:15.102Z",
  "workspace": "jarvis",
  "schema_version": 1,
  "stage": "AUTHORIZE",
  "actor": "control-plane",
  "event_type": "LEASE_GRANTED",
  "execution_id": "exec_9821_codex",
  "task_id": "task-104",
  "payload": {
    "agent": "codex",
    "files": ["src/auth/token.py"],
    "duration_minutes": 30,
    "expires_at": "2026-09-22T14:32:15Z"
  }
}
```

### Field Definitions

| Field | Type | Description |
|---|---|---|
| `event_id` | `str` | Unique, monotonically ascending identifier (`evt_<date>_<seq>`). |
| `sequence` | `int` | Monotonically increasing sequence integer per workspace. |
| `timestamp` | `str` | ISO 8601 UTC timestamp with millisecond precision. |
| `workspace` | `str` | Target workspace slug (`jarvis`, `titan`, `global`, etc.). |
| `schema_version`| `int` | Schema specification version (currently `1`). |
| `stage` | `enum` | Pipeline stage: `PROPOSE`, `AUTHORIZE`, `OBSERVE`, `RECORD`. |
| `actor` | `str` | Identity of initiator: `agent:<name>`, `control-plane`, `os`, `human`. |
| `event_type` | `str` | Formal typed event name (see Catalog below). |
| `execution_id` | `str` | Correlation ID tying proposals, authorizations, and observed runs. |
| `task_id` | `str` | Optional task correlation ID. |
| `payload` | `dict`| Event-specific payload schema. |

---

## 3. Standard Event Types Catalog

### A. Lifecycle & Task Events
* `TASK_PROPOSED`: Worker/JARVIS submits desired task creation.
* `TASK_CREATED`: Control plane validates parameters and creates task in `BACKLOG` or `READY`.
* `TASK_BLOCKED`: Dependency graph evaluation marks task blocked on antecedent edges.
* `TASK_UNBLOCKED`: Antecedents completed; task moved to `READY`.
* `TASK_DISPATCHED`: Worker process spawned with prompt and leases.
* `TASK_COMPLETION_PROPOSED`: Worker claims task complete and supplies evidence handle.
* `TASK_COMPLETED`: Evidence validated by ReviewGate; state moved to `DONE`.

### B. Concurrency & Lease Events
* `LEASE_REQUESTED`: Agent requests reservation of file paths.
* `LEASE_GRANTED`: Files verified uncontested; exclusive lease token issued.
* `LEASE_DENIED`: Target file conflict detected (`LeaseConflict`).
* `LEASE_RELEASED`: Orderly release of file leases at session close.
* `LEASE_EXPIRED`: Stale lease reclaimed by heartbeat or sweep.

### C. OS Observation Events
* `PROCESS_SPAWNED`: Subprocess started with PID, command line, and working directory.
* `PROCESS_TERMINATED`: Subprocess exited with measured exit code, duration, and output size.
* `TEST_OBSERVED`: Test harness run parsed; records passed/failed test counts and command exit code.
* `GIT_DIFF_OBSERVED`: Working tree diff scanned; records modified/added/deleted paths.

### D. Knowledge & Claims Events
* `CLAIM_PROPOSED`: Fact submitted with source file and initial evidence.
* `CLAIM_RECORDED`: Fact anchored to current Git commit hash and dependency list.
* `CLAIM_STALE_DETECTED`: Git changes touch claim dependencies; moved to `NEEDS_REVALIDATION`.
* `CLAIM_VERIFIED`: Fact re-tested against current HEAD; returned to `ACTIVE`.
* `CLAIM_SUPERSEDED`: Fact contradicted and linked to replacement claim ID.
* `CLAIM_DISPUTED`: Counter-evidence registered against claim.

---

## 4. Immutability & Event Writer Guarantees

1. **Strict Append-Only:** Events are opened with `O_APPEND`. Existing lines are never updated or rewritten.
2. **Synchronous Sequence Ordering:** The `EventWriter` serializes events under the vault's advisory lock (`.lock`), ensuring sequences are strictly gapless and monotonic.
3. **Write Precedence:** The event must be flushed and fsynced to disk **before** any materialized projection (e.g. updating `tasks/task-104.md`) is written.
4. **Crash Recovery:** If a crash occurs between the event append and the projection update, replaying the event log reconciles the materialized view.

---

## 5. Canonical State Vocabularies & Transition Machine (Task 1)

Mission Control projections and provider adapters must strictly adhere to the authoritative backend state vocabulary. No UI projection may invent, infer, or display states that lack durable backend backing.

### A. State Vocabularies

| Category | Canonical States | Meaning / Invariants |
|---|---|---|
| **Task** | `backlog`, `blocked`, `planning`, `coordinating`, `ready`, `running`, `review`, `done` | Authoritative task board statuses. `done` is terminal. |
| **DAG Node** | `unmet_prerequisites`, `ready`, `in_progress`, `satisfied`, `failed` | Derived dependency execution state. |
| **Worker Session** | `active`, `ended`, `stale`, `interrupted` | Active or historical worker lease session. |
| **Lease** | `granted`, `contested`, `released`, `expired`, `denied` | Exclusive filesystem write lock state. |
| **Claim** | `provisional`, `established`, `canonical`, `needs_revalidation`, `superseded`, `disputed`, `expired` | Epistemic knowledge maturity state. |
| **Evidence** | `unattested`, `bootstrap_verified`, `witness_verified`, `forged`, `tampered`, `rejected` | Machine-execution proof state. |
| **Attestation** | `none`, `bootstrap`, `installed`, `unavailable` | Cryptographic trust mode backing receipts. |
| **Review** | `unreviewed`, `pending_evidence`, `peer_reviewed`, `approved`, `rejected` | ReviewGate audit decision. |
| **Health** | `healthy`, `degraded`, `failing`, `offline`, `unauthorized`, `unavailable` | Empirical worker and service health. |
| **Error** | `unauthorized`, `unavailable`, `conflict`, `stale_lease`, `gate_refused`, `timeout` | Explicit failure classifications. |

### B. Valid Task State Transitions

```
[backlog] -------> [planning] / [coordinating] / [ready] / [blocked]
[planning] ------> [ready] / [running] / [blocked] / [backlog]
[coordinating] --> [ready] / [planning] / [blocked] / [backlog]
[ready] ---------> [running] / [blocked] / [backlog]
[running] -------> [review] / [ready] / [blocked]
[blocked] -------> [backlog] / [planning] / [coordinating] / [ready]
[review] --------> [done] (with evidence receipt) / [running] / [blocked]
[done] ----------> TERMINAL (reopening requires audited operator reset)
```

Direct jumps from `backlog` to `done`, or closing cards without review receipts and active sessions, are rejected by `events.validate_task_transition` and `board.move`.

---

## 6. Provider/Executor Capability Advertisement Matrix

Adapters must advertise their actual capabilities rather than allowing the UI to assume feature parity. Unavailable or platform-quarantined capabilities are returned explicitly with reasons.

| Capability | Local Process | Windows Witness Service | HTTP Control Surface | MCP Stdio Surface |
|---|---|---|---|---|
| `supports_streaming_logs` | Yes | No | Yes | No |
| `supports_pty_terminal` | No (Windows nt) | No | No | No |
| `supports_browser_verification` | Yes | No | No | No |
| `supports_diff_inspection` | Yes | No | Yes | Yes |
| `supports_filesystem_lease` | Yes | Yes | Yes | Yes |
| `supports_attestation` | Yes | Yes (if root installed) | Yes | Yes |
| `supports_cancellation` | Yes | No | Yes | No |
| `auth_mode` | `local_process` | `named_pipe` | `http_bearer` | `mcp_stdio` |

---

## 7. Legacy & Speculative Field Migration

To prevent speculative UI states, the following field mapping is enforced:

* **Deprecated / Unsupported (Cut from UI):**
  - `speculative_progress` (No fake progress bars or animated estimations)
  - `fake_health_percent` (No unbacked health gauges)
  - `auto_handshake` (No bearer-only or fabricated handshakes)
  - `decorative_telemetry` (No telemetry without cryptographic/audit provenance)
  - `autonomous_handoff` (No unbacked autonomous reassignments)
  - `bearer_only_remote` (No remote control without local process/seat attribution)
* **Canonical Fields:**
  - `task_id`, `status`, `agent`, `leases`, `receipt_id`, `test_status`, `spec_id`, `phase`, `depends_on`

---

## 8. Workspace Cockpit & Portable Bundle Specification (Phase 4 / Task 4)

### A. Workspace Cockpit Projection (`/api/workspace/cockpit`)
Exposes comprehensive workspace and task inspection state without requiring raw vault file reads from the browser:
- `workspace`: Resolved workspace metadata and root filesystem path.
- `task`: Authoritative task record (frontmatter and body).
- `changed_files`: Aggregated list of all files leased or modified by the active task.
- `diff`: Authoritative unified diff and diffstat from local git index/working tree.
- `logs`: Streaming execution logs captured during agent dispatch runs.
- `terminal_preview`: Explicit capability advertisement (e.g., PTY unsupported natively on Windows).
- `claims`: Recent claims recorded in the workspace scope.
- `leases`: Current active file leases and session holders.
- `evidence`: Execution receipts and witness attestation records.
- `reviews`: Deliberation records, proposals, objections, and adjudication decisions.

### B. Portable Workspace Bundle (`/api/workspace/export` & `/api/workspace/import`)
Self-contained, portable JSON bundle enabling zero-hosted workspace replication and offline backup:
```json
{
  "metadata": {
    "version": "1.0",
    "workspace": "slug",
    "exported_at": "ISO-8601",
    "provenance": "canonical_engine"
  },
  "records": {
    "specs": [...],
    "tasks": [...],
    "claims": [...],
    "sessions": [...],
    "context": [...]
  },
  "receipts": [...],
  "events": [...]
}
```
Import round-trips cleanly into any local workspace without requiring cloud services or data loss.

---

## 7. Canonical State Vocabularies & Transition Machine (P0.3)

All system events, projections, and API endpoints adhere strictly to the versioned canonical state vocabularies:

| Vocabulary | Canonical Values |
|---|---|
| `task` | `backlog`, `blocked`, `planning`, `coordinating`, `ready`, `running`, `review`, `done` |
| `dag_node` | `unmet_prerequisites`, `ready`, `in_progress`, `satisfied`, `failed` |
| `session` | `active`, `ended`, `stale`, `interrupted` |
| `lease` | `granted`, `contested`, `released`, `expired`, `denied` |
| `claim` | `provisional`, `established`, `canonical`, `needs_revalidation`, `superseded`, `disputed`, `expired` |
| `evidence` | `unattested`, `bootstrap_verified`, `witness_verified`, `forged`, `tampered`, `rejected` |
| `attestation` | `none`, `bootstrap`, `installed`, `unavailable` |
| `trust_capability` | `trusted_witness`, `bootstrap`, `unavailable`, `coordination_only` |
| `agent_presence` | `running`, `blocked`, `review`, `idle`, `stale` |
| `review` | `unreviewed`, `pending_evidence`, `peer_reviewed`, `approved`, `rejected` |
| `health` | `healthy`, `degraded`, `failing`, `offline`, `unauthorized`, `unavailable` |
| `error` | `unauthorized`, `unavailable`, `conflict`, `stale_lease`, `gate_refused`, `timeout` |

### Invariant Rules:
1. **No Speculative States:** Unknown or legacy states are rejected at ingest; speculative telemetry is deprecated.
2. **Terminal Done:** `done` is terminal; completed tasks cannot jump back to `running` or `review` without an explicit re-open workflow.
3. **DAG Consistency:** Tasks with unmet antecedent edges evaluate deterministically to `unmet_prerequisites` or `blocked`.



