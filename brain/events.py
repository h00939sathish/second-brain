# -*- coding: utf-8 -*-
"""Canonical append-only event stream for the Local Agent Control Plane.

The event log is the immutable historical source of truth.
Projections (Markdown files in tasks/, claims/, sessions/) are materialized views.
"""

import json
import os
from pathlib import Path

from . import const, workspaces as ws_mod
from .errors import BrainError
from .paths import FileLock, now


class EventWriteError(BrainError):
    """An audit event could not be durably recorded.

    Raised instead of being swallowed: a state transition whose audit record
    failed to land must abort loudly (spec-20261105-a1e6be req 2), not continue
    as if the stream still tells the truth.
    """


def events_dir(workspace: str = "") -> Path:
    slug = workspace or ws_mod.default_workspace()
    directory = ws_mod.subdir(slug, "events")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _seq_file(slug: str) -> Path:
    return events_dir(slug) / ".sequence"


def _narrow_lock(slug: str):
    """Dedicated lock for sequence allocation + append.

    Never coupled to the global vault lock: the vault lock (if held) is always
    taken BEFORE this one, so no emit path can invert the order and deadlock.
    """
    return FileLock(events_dir(slug) / ".sequence.lock", timeout=60,
                    command="event-stream-append", workspace=slug)


def _alloc_next_locked(slug: str) -> int:
    """Read .sequence, persist seq+1 atomically on this lock's turn. Caller holds it."""
    path = _seq_file(slug)
    if path.exists():
        try:
            seq = int(path.read_text(encoding="utf-8").strip())
        except (ValueError, OSError) as exc:
            raise EventWriteError(f"sequence file {path} unreadable: {exc}")
    else:
        seq = 0
    seq += 1
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        try:
            os.write(fd, (str(seq) + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        raise EventWriteError(f"could not persist sequence in {path}: {exc}")
    return seq


def _append_line(log_path: Path, line: bytes) -> None:
    """One atomic append: single write() at the end of the log, then fsync.

    Module-level so tests can fail it with one patch and so run-time callers
    always get the same honest failure.
    """
    try:
        fd = os.open(log_path, os.O_APPEND | os.O_CREAT | os.O_WRONLY)
        try:
            os.write(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        raise EventWriteError(f"could not append event to {log_path}: {exc}")


def emit(event_type: str, stage: str = "AUTHORIZE", actor: str = "control-plane",
         workspace: str = "", task_id: str = "", execution_id: str = "",
         payload: dict = None) -> dict:
    """Record an immutable event to the append-only stream.

    Raises EventWriteError when the record cannot be landed durably: the caller
    decides whether its flow may continue without an audit trail.
    """
    slug = workspace or ws_mod.default_workspace()
    if stage not in const.EVENT_STAGES:
        stage = "AUTHORIZE"

    with _narrow_lock(slug):
        seq = _alloc_next_locked(slug)
        ts = now()
        date_str = ts[:10]  # YYYY-MM-DD
        event_id = f"evt_{date_str.replace('-', '')}_{seq:06d}"

        record = {
            "event_id": event_id,
            "sequence": seq,
            "timestamp": ts,
            "workspace": slug,
            "schema_version": const.EVENT_SCHEMA_VERSION,
            "stage": stage,
            "actor": actor,
            "event_type": event_type,
            "execution_id": execution_id or "",
            "task_id": task_id or "",
            "payload": payload or {},
        }

        log_path = events_dir(slug) / f"{date_str}.jsonl"
        try:
            _append_line(log_path, (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
        except EventWriteError:
            raise
        except OSError as exc:
            raise EventWriteError(f"could not append event to {log_path}: {exc}")

    return record


def audit_stream(workspace: str = "", date: str = "",
                 all_workspaces: bool = False) -> tuple:
    """Audit the recorded stream: first gap, first duplicate, truncated lines.

    Returns (problems, scope). scope states exactly what was examined —
    workspaces, date filter, files with record counts, overall sequence range —
    so a verdict can never be quoted without its basis. When nothing was
    examined (e.g. a --date with no file), a 'nothing to verify' problem is
    returned: 'clean' may never be printed about files that were never read.
    """
    slugs = ws_mod.all_slugs() if all_workspaces else [workspace or ws_mod.default_workspace()]
    scope = {"workspaces": slugs, "date": date, "files": [], "records": 0,
             "sequences": ""}
    problems = []
    seq_min = seq_max = None

    for slug in slugs:
        edir = events_dir(slug)
        if not edir.is_dir():
            continue
        files = [edir / f"{date}.jsonl"] if date else sorted(edir.glob("*.jsonl"))

        seen = set()
        last_seq = 0
        for file_path in files:
            if not file_path.is_file():
                continue
            try:
                with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
            except OSError as exc:
                problems.append({"kind": "unreadable file", "file": str(file_path),
                                 "line": 0, "detail": str(exc)})
                continue
            records = 0
            lines = content.splitlines()
            for lineno, line in enumerate(lines, start=1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                    seq = int(item.get("sequence", -1))
                    if seq < 0:
                        raise ValueError("no sequence")
                except (json.JSONDecodeError, ValueError):
                    is_last = lineno == len(lines) and not content.endswith("\n")
                    problems.append({"kind": "truncated trailing line" if is_last
                                     else "malformed line",
                                     "file": str(file_path), "line": lineno})
                    continue
                records += 1
                seq_min = seq if seq_min is None else min(seq_min, seq)
                seq_max = seq if seq_max is None else max(seq_max, seq)
                if seq in seen:
                    problems.append({"kind": "duplicate", "file": str(file_path),
                                     "line": lineno, "sequence": seq})
                    continue
                if last_seq and seq > last_seq + 1:
                    problems.append({"kind": "gap", "file": str(file_path), "line": lineno,
                                     "missing": list(range(last_seq + 1, seq)),
                                     "sequence": seq})
                seen.add(seq)
                last_seq = max(last_seq, seq)
            scope["files"].append({"file": file_path.name, "records": records})
            scope["records"] += records

    if seq_min is not None:
        scope["sequences"] = (str(seq_min) if seq_min == seq_max
                              else f"{seq_min}-{seq_max}")
    if not scope["files"]:
        where = f"date {date} in {', '.join(slugs)}" if date else f"{', '.join(slugs)}"
        problems.append({"kind": "nothing to verify", "detail":
                         f"no event files for {where} — nothing was examined"})

    return problems, scope


def verify_stream(workspace: str = "", date: str = "", all_workspaces: bool = False) -> list:
    """Back-compat wrapper: audit_stream's problems list only.

    Callers that need the examined scope must use audit_stream().
    """
    problems, _scope = audit_stream(workspace=workspace, date=date,
                                    all_workspaces=all_workspaces)
    return problems


def read_events(workspace: str = "", date: str = "", event_type: str = "",
                task_id: str = "", stage: str = "", actor: str = "",
                limit: int = 100, reverse: bool = False, oldest: bool = False,
                all_workspaces: bool = False) -> list:
    """Query the event stream with filtering and sequence ordering."""
    if oldest:
        reverse = False
    slugs = ws_mod.all_slugs() if all_workspaces else [workspace or ws_mod.default_workspace()]
    events = []

    for slug in slugs:
        edir = events_dir(slug)
        if not edir.is_dir():
            continue

        if date:
            files = [edir / f"{date}.jsonl"]
        else:
            files = sorted(edir.glob("*.jsonl"))

        for file_path in files:
            if not file_path.is_file():
                continue
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            item = json.loads(line)
                        except json.JSONDecodeError:
                            continue

                        if event_type and item.get("event_type") != event_type:
                            continue
                        if task_id and item.get("task_id") != task_id:
                            continue
                        if stage and item.get("stage") != stage:
                            continue
                        if actor and item.get("actor") != actor:
                            continue

                        events.append(item)
            except OSError:
                continue

    events.sort(key=lambda e: (e.get("timestamp", ""), e.get("sequence", 0)), reverse=reverse)
    return events[:limit] if limit > 0 else events


# ============================================================================
# Canonical Runtime Event & State Contracts (spec-20261112-1f8063 / Task 1)
# ============================================================================

TASK_STATES = (
    "backlog", "blocked", "planning", "coordinating", "ready", "running", "review", "done"
)

# Canonical state transitions
TASK_TRANSITIONS = {
    "backlog": {"planning", "coordinating", "ready", "blocked"},
    "planning": {"coordinating", "ready", "running", "blocked", "backlog"},
    "coordinating": {"ready", "planning", "blocked", "backlog"},
    "ready": {"running", "blocked", "backlog"},
    "running": {"review", "ready", "blocked"},
    "blocked": {"backlog", "planning", "coordinating", "ready"},
    "review": {"done", "running", "blocked"},
    "done": set(),  # Terminal state
}

DAG_NODE_STATES = (
    "unmet_prerequisites", "ready", "in_progress", "satisfied", "failed"
)

WORKER_SESSION_STATES = (
    "active", "ended", "stale", "interrupted"
)

LEASE_STATES = (
    "granted", "contested", "released", "expired", "denied"
)

CLAIM_STATES = (
    "provisional", "established", "canonical", "needs_revalidation", "superseded", "disputed", "expired"
)

EVIDENCE_STATES = (
    "unattested", "bootstrap_verified", "witness_verified", "forged", "tampered", "rejected"
)

ATTESTATION_STATES = (
    "none", "bootstrap", "installed", "unavailable"
)

TRUST_CAPABILITY_STATES = (
    "trusted_witness", "bootstrap", "unavailable", "coordination_only"
)

AGENT_PRESENCE_STATES = (
    "running", "blocked", "review", "idle", "stale"
)

REVIEW_STATES = (
    "unreviewed", "pending_evidence", "peer_reviewed", "approved", "rejected"
)

HEALTH_STATES = (
    "healthy", "degraded", "failing", "offline", "unauthorized", "unavailable"
)

ERROR_STATES = (
    "unauthorized", "unavailable", "conflict", "stale_lease", "gate_refused", "timeout"
)

LEGACY_FIELD_MAP = {
    # Unsupported speculative fields cut from UI
    "speculative_progress": None,
    "fake_health_percent": None,
    "auto_handshake": None,
    "decorative_telemetry": None,
    "autonomous_handoff": None,
    "bearer_only_remote": None,
    # Supported canonical fields
    "task_id": "task_id",
    "status": "status",
    "agent": "agent",
    "leases": "leases",
    "receipt_id": "receipt_id",
    "test_status": "test_status",
    "spec_id": "spec_id",
    "phase": "phase",
    "depends_on": "depends_on",
}


def validate_task_transition(from_state: str, to_state: str) -> tuple:
    """Validate task state transition against canonical state machine.

    Returns (is_valid: bool, reason: str).
    """
    from_s = (from_state or "").strip().lower()
    to_s = (to_state or "").strip().lower()

    if from_s not in TASK_STATES:
        return False, f"invalid source state: {from_s!r}; must be one of {TASK_STATES}"
    if to_s not in TASK_STATES:
        return False, f"invalid target state: {to_s!r}; must be one of {TASK_STATES}"

    if from_s == to_s:
        return True, f"no-op transition: already in {to_s}"

    allowed = TASK_TRANSITIONS.get(from_s, set())
    if to_s in allowed:
        return True, f"valid transition from {from_s} to {to_s}"

    return False, f"illegal transition from {from_s} to {to_s}; allowed targets: {sorted(allowed) or 'none (terminal)'}"


def evaluate_dag_node_state(task_id: str, depends_on: list, task_status_lookup: dict) -> str:
    """Evaluate canonical DAG node state based on prerequisite statuses."""
    curr_status = task_status_lookup.get(task_id, "backlog")
    if curr_status == "done":
        return "satisfied"
    if curr_status in ("running", "review"):
        return "in_progress"

    for dep in (depends_on or []):
        dep_status = task_status_lookup.get(dep, "backlog")
        if dep_status != "done":
            return "unmet_prerequisites"

    return "ready"


VOCABULARIES = {
    "task": TASK_STATES,
    "dag_node": DAG_NODE_STATES,
    "session": WORKER_SESSION_STATES,
    "lease": LEASE_STATES,
    "claim": CLAIM_STATES,
    "evidence": EVIDENCE_STATES,
    "attestation": ATTESTATION_STATES,
    "trust_capability": TRUST_CAPABILITY_STATES,
    "agent_presence": AGENT_PRESENCE_STATES,
    "review": REVIEW_STATES,
    "health": HEALTH_STATES,
    "error": ERROR_STATES,
}


def validate_state(vocabulary: str, value: str) -> tuple:
    """Validate a state value against a canonical vocabulary.

    Returns (is_valid: bool, reason: str).
    """
    vocab = VOCABULARIES.get(vocabulary)
    if vocab is None:
        return False, f"unknown vocabulary: {vocabulary!r}; available: {sorted(VOCABULARIES.keys())}"
    v = (value or "").strip().lower()
    if v in vocab:
        return True, "valid"
    return False, f"invalid {vocabulary} state: {v!r}; must be one of {vocab}"


def check_legacy_field(field_name: str) -> tuple:
    """Check field against legacy/canonical mapping.

    Returns (supported: bool, canonical_field_name: Optional[str], note: str).
    """
    if field_name not in LEGACY_FIELD_MAP:
        return True, field_name, "custom or unmapped field"
    canonical = LEGACY_FIELD_MAP[field_name]
    if canonical is None:
        return False, None, f"field {field_name!r} is speculative/legacy and deprecated by Mission Control rebuild"
    return True, canonical, f"field maps to canonical {canonical}"

