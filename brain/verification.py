# -*- coding: utf-8 -*-
"""Automated Epistemic RAG Task Pre-Review Verification Gate (dec_20261121_b4c556).

Provides deterministic verification of tasks prior to card transition into [review]
or [done]:
- Validates active/finished session linkage.
- Parses deterministic test status receipts for passing assertions.
- Retrieves grounded active invariants and linked spec constraints via Epistemic RAG.
- Provides an audited --force bypass recording an immutable event receipt.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from . import coordination, events, rag, store, workspaces as ws_mod


def is_test_status_passing(test_status: str) -> bool:
    """Deterministic parser evaluating whether test_status indicates passing tests.

    Requires explicit passing tokens ('passed', 'ok', 'pass') and rejects unhandled
    failures, errors, or fatal crashes unless explicitly noted as 0 failures.
    """
    cleaned = (test_status or "").strip().lower()
    if not cleaned:
        return False

    # Check for failure indicators
    has_failure = False
    if "failed" in cleaned or "failure" in cleaned:
        # Check if it says '0 failed' or 'failures=0' or '0 failures'
        if not re.search(r"\b0\s*(?:failed|failures)\b", cleaned) and not re.search(r"failures\s*=\s*0", cleaned):
            has_failure = True

    if "error" in cleaned:
        if not re.search(r"\b0\s*errors?\b", cleaned) and not re.search(r"errors\s*=\s*0", cleaned):
            has_failure = True

    if has_failure:
        return False

    # Check for positive pass indicators
    has_pass = bool(re.search(r"\b(?:passed|pass|ok|green|all\s+\d+\s+passed)\b", cleaned))
    return has_pass


def get_task_linked_sessions(task_id: str, workspace: str = "") -> List[Dict[str, Any]]:
    """Retrieve all sessions linked to a given task ID."""
    slug = workspace or ws_mod.default_workspace()
    sessions = coordination.list_sessions(workspace=slug)
    linked = []
    for s in sessions:
        fm = s.get("fm", {})
        if fm.get("task_id") == task_id or fm.get("project") == task_id:
            linked.append(s)
    return linked


def retrieve_grounded_invariants(
    task: Dict[str, Any],
    workspace: str = "",
    limit: int = 5,
) -> List[Dict[str, Any]]:
    """Retrieve active invariant claims relevant to this task via Epistemic RAG."""
    slug = workspace or ws_mod.default_workspace()
    fm = task.get("fm", {})
    title = fm.get("title", "")
    files = " ".join(fm.get("files", []) or [])
    query = f"{title} {files}".strip()
    if not query:
        return []

    try:
        return rag.hybrid_search(
            kind="claims",
            query=query,
            workspace=slug,
            limit=limit,
            filters={"status": "active"},
            primary_workspace=slug,
        )
    except Exception:
        return []


def verify_task_gate(
    task_id: str,
    workspace: str = "",
    force: bool = False,
    notes: str = "",
) -> Tuple[bool, str, Dict[str, Any]]:
    """Evaluate task against deterministic verification criteria and Epistemic RAG.

    Returns: (passed: bool, message: str, details: dict)
    """
    slug = workspace or ws_mod.default_workspace()
    task = store.read_record("tasks", task_id, slug)
    if not task:
        # Check global workspace fallback
        task = store.read_record("tasks", task_id, "global")
        if not task:
            return False, f"Task '{task_id}' not found in workspace '{slug}'", {}

    tfm = task.get("fm", {})
    details: Dict[str, Any] = {
        "task_id": task_id,
        "workspace": slug,
        "title": tfm.get("title", ""),
        "sessions": [],
        "test_status": "",
        "spec_id": tfm.get("spec_id", ""),
        "invariants": [],
        "bypassed": False,
    }

    # Audit-logged operator bypass
    if force:
        audit_note = (notes or "").strip()
        if not audit_note:
            return False, "--force requires --notes detailing reason for verification bypass", details

        details["bypassed"] = True
        details["bypass_notes"] = audit_note
        events.emit(
            "VERIFICATION_GATE_BYPASS",
            workspace=slug,
            task_id=task_id,
            payload={"reason": audit_note, "actor": tfm.get("agent", "operator")},
        )
        return True, f"Verification gate bypassed: {audit_note}", details

    # 1. Linked Session Presence Check
    linked_sessions = get_task_linked_sessions(task_id, slug)
    if not linked_sessions:
        return False, f"Refused: No session linked to task '{task_id}'. Run 'brain start --task-id {task_id}'.", details

    details["sessions"] = [s.get("id") for s in linked_sessions]

    # 2. Test Status Receipt Verification
    # Evaluate the most recent session
    latest_session = linked_sessions[0]
    test_status = latest_session.get("fm", {}).get("test_status", "")
    details["test_status"] = test_status

    if not is_test_status_passing(test_status):
        return (
            False,
            f"Refused: Session '{latest_session.get('id')}' lacks verified passing test status (found: '{test_status}'). "
            "Pass --force with --notes to bypass if non-code task.",
            details,
        )

    # 3. Linked Spec Verification
    spec_id = tfm.get("spec_id", "")
    if spec_id:
        spec = store.read_record("specs", spec_id, slug)
        if not spec and slug != "global":
            spec = store.read_record("specs", spec_id, "global")
        if not spec:
            return False, f"Refused: Linked spec '[[{spec_id}]]' does not exist in vault.", details
        details["spec_title"] = spec.get("fm", {}).get("title", "")

    # 4. Epistemic RAG Invariant Retrieval
    invariants = retrieve_grounded_invariants(task, slug)
    details["invariants"] = [
        {"id": inv.get("id"), "claim": inv.get("claim", "")[:80], "maturity": inv.get("maturity")}
        for inv in invariants
    ]

    return True, f"Verification gate passed for task '{task_id}'.", details
