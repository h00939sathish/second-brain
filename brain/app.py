# -*- coding: utf-8 -*-
"""Shared application service boundary (P0.5).

Unifies actor attribution, authentication, mutation locking, receipt recording,
and event dispatch across CLI, HTTP, and MCP interfaces.
"""

from contextlib import contextmanager
import hmac
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import paths
from . import board, const, events, evidence
from .errors import BrainError
from .paths import lock, lock_status, now


# ---- 1. Actor & Auth Service ---------------------------------------------


def resolve_actor(
    explicit_agent: Optional[str] = None,
    body: Optional[Dict[str, Any]] = None,
    default_seat: Optional[str] = None,
    strict_forgery_check: bool = False,
) -> Tuple[str, str]:
    """Resolve actor identifier string and canonical seat across CLI, HTTP, and MCP.

    Returns (actor_label: str, seat: str).
    E.g. ("agent:opencode", "opencode") or ("seat:agy", "agy").
    When strict_forgery_check is True, raises BrainError if explicit agent contradicts declared seat.
    For HTTP/MCP proxy requests, explicit body agent wins over the serving seat.
    """
    declared = board.resolve_agent(default_seat or os.environ.get("BRAIN_AGENT", "").strip())
    target = explicit_agent or (str((body or {}).get("agent") or "") if body else "")
    wanted = board.resolve_agent(target) if target else ""

    if strict_forgery_check and declared and wanted and wanted != declared and declared != "unknown":
        raise BrainError(f"cannot act as {wanted}: this process is declared as {declared} in $BRAIN_AGENT")

    if wanted and wanted != "unknown":
        return f"agent:{wanted}", wanted
    return f"seat:{declared or 'operator'}", declared or "operator"


def verify_token(supplied_header: str, expected_token: str) -> bool:
    """Constant-time bearer token check."""
    prefix = "Bearer "
    if not supplied_header or not supplied_header.startswith(prefix):
        return False
    token = supplied_header[len(prefix):].strip()
    return hmac.compare_digest(token, expected_token.strip())


# ---- 2. Mutation & Lock Service ------------------------------------------


@contextmanager
def mutation_context(
    command: str,
    workspace: str = "",
    timeout: Optional[float] = None,
    actor: str = "",
):
    """Unified mutation lock wrapper for state changes across all protocols.

    Acquires the vault sequence lock with bounded timeout.
    """
    timeout_val = 0.25 if timeout is None else timeout
    with lock(timeout=timeout_val, command=command, workspace=workspace):
        yield


def check_lock_status() -> Dict[str, Any]:
    """Inspect current vault lock state."""
    return lock_status()


# ---- 3. Receipt Service ---------------------------------------------------


def record_execution_receipt(
    task_id: str,
    command: str,
    exit_code: int,
    stdout: str = "",
    stderr: str = "",
    workspace: str = "",
    session_id: str = "",
    cwd: str = "",
) -> Dict[str, Any]:
    """Shared execution receipt recording service with attestation."""
    return evidence.record_receipt(
        task_id=task_id,
        command=command,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        workspace=workspace,
        session_id=session_id,
        cwd=cwd,
    )


# ---- 4. Event Service -----------------------------------------------------


def emit_canonical_event(
    event_type: str,
    stage: str = "MUTATE",
    workspace: str = "",
    task_id: str = "",
    actor: str = "",
    payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Emit an event through the shared canonical event pipeline."""
    return events.emit(
        event_type=event_type,
        stage=stage,
        workspace=workspace,
        task_id=task_id,
        actor=actor,
        payload=payload or {},
    )
