# -*- coding: utf-8 -*-
"""Windows privileged witness client and CLI command handler (W2).

Spec: spec-20261105-8c6903.
Provides:
- Named pipe communication with \\\\.\\pipe\\brain-witness
- 'brain witness install | status | uninstall' CLI
- Discovery of pipe reachability, service status, and sealed receipts.
"""

import json
import os
import sys
import time
from pathlib import Path

from . import attest, const, paths, service
from .errors import BrainError

PIPE_NAME = service.PIPE_NAME


def pipe_is_reachable(pipe_name: str = PIPE_NAME, timeout_ms: int = 500) -> bool:
    """Check whether the witness service named pipe is reachable."""
    if os.name != "nt":
        return False
    try:
        # Try pinging the named pipe
        resp = transact({"action": "ping"}, pipe_name=pipe_name, timeout=timeout_ms / 1000.0)
        return resp.get("status") == "ok" and resp.get("pong") is True
    except Exception:
        return False


def transact(request: dict, pipe_name: str = PIPE_NAME, timeout: float = 60.0) -> dict:
    """Send a request dictionary to the named pipe and receive the response dictionary."""
    if os.name != "nt":
        raise NotImplementedError("Named pipe transactions are Windows-only")

    # Connect to pipe via built-in open with retry for busy/re-opening pipe
    deadline = time.time() + timeout
    f = None
    last_err = None
    while time.time() < deadline:
        try:
            f = open(pipe_name, "r+b", buffering=0)
            break
        except (FileNotFoundError, OSError) as exc:
            last_err = exc
            time.sleep(0.02)
    if f is None:
        raise RuntimeError(f"witness service unreachable at {pipe_name}: {last_err}")

    try:
        with f:
            payload = json.dumps(request, default=str).encode("utf-8") + b"\n"
            f.write(payload)

            # Read response line
            chunks = []
            start = time.time()
            while True:
                chunk = f.read(4096)
                if not chunk:
                    break
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
                if time.time() - start > timeout:
                    raise TimeoutError(f"timeout waiting for response from {pipe_name}")

            raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
            if not raw:
                raise RuntimeError("empty response from witness service")
            return json.loads(raw)
    except (FileNotFoundError, OSError) as exc:
        raise RuntimeError(f"witness service unreachable at {pipe_name}: {exc}") from exc


def is_auto_completion_allowed() -> tuple:
    """Evaluate whether evidence-based task auto-completion is allowed on this host (P0.2).

    Returns (allowed: bool, reason: str).
    """
    cap = attest.capability()
    if cap == attest.CAPABILITY_COORDINATION_ONLY:
        return False, "coordination-only mode active: evidence-based auto-completion disabled"
    if cap == attest.CAPABILITY_UNAVAILABLE:
        return False, "trust capability unavailable: evidence-based auto-completion disabled"
    strict = (os.environ.get("BRAIN_STRICT_TRUST") == "1")
    if os.name == "nt":
        pipe_reach = pipe_is_reachable()
        if not pipe_reach:
            if strict:
                return False, "strict release gate: Windows witness named pipe unreachable"
            return True, "bootstrap mode: witness unreachable, advisory execution evidence accepted"
        if not attest.installed():
            if strict:
                return False, "strict release gate: root trust anchor is not installed"
            return True, "bootstrap mode with witness pipe reachable"
        return True, "trusted witness verified on Windows"
    if strict and not attest.installed():
        return False, "strict release gate: POSIX witness trust root not installed"
    return True, "witness or bootstrap execution allowed"


def last_sealed_receipt(workspace: str = "") -> dict | None:
    """Find the most recent sealed receipt across workspaces."""
    vault = paths.VAULT
    ws_dir = vault / "workspaces"
    if not ws_dir.is_dir():
        return None

    if workspace:
        targets = [ws_dir / workspace / "receipts"]
    else:
        targets = [d / "receipts" for d in ws_dir.iterdir() if d.is_dir()]

    newest_file = None
    newest_mtime = 0.0

    for r_dir in targets:
        if not r_dir.is_dir():
            continue
        try:
            for item in r_dir.glob("*.json"):
                try:
                    mtime = item.stat().st_mtime
                    if mtime > newest_mtime:
                        newest_mtime = mtime
                        newest_file = item
                except OSError:
                    continue
        except OSError:
            continue

    if not newest_file:
        return None

    try:
        data = json.loads(newest_file.read_text(encoding="utf-8"))
        return {
            "receipt_id": data.get("receipt_id") or newest_file.stem,
            "task_id": data.get("task_id", ""),
            "workspace": data.get("workspace", ""),
            "timestamp": data.get("timestamp", ""),
            "path": str(newest_file),
            "verified": data.get("verified", False),
        }
    except Exception:
        return {
            "receipt_id": newest_file.stem,
            "path": str(newest_file),
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(newest_mtime)),
        }


def cmd_witness(args, out, cfg) -> int:
    """Handle 'brain witness install | status | uninstall'."""
    action = getattr(args, "action", "") or "status"

    if action == "status":
        mode = attest.mode()
        cap = attest.capability()
        fpr = attest.fingerprint() or "(none)"
        pipe_reach = pipe_is_reachable()
        svc_state = service.service_state()
        last_rcpt = last_sealed_receipt()
        allowed, auto_reason = is_auto_completion_allowed()

        if pipe_reach and attest.installed():
            auto_status_label = "enabled (trusted witness active)"
        elif cap == attest.CAPABILITY_BOOTSTRAP and os.environ.get("BRAIN_STRICT_TRUST") != "1":
            auto_status_label = "advisory (bootstrap trust; disabled under strict release gate)"
        else:
            auto_status_label = f"disabled ({auto_reason})"

        status_data = {
            "mode": mode,
            "capability": cap,
            "key_fingerprint": fpr,
            "pipe_reachability": "reachable" if pipe_reach else "unreachable",
            "pipe_path": PIPE_NAME,
            "service_state": svc_state,
            "auto_completion": auto_status_label,
            "last_sealed_receipt": last_rcpt,
        }

        rcpt_str = "(none)"
        if last_rcpt:
            rcpt_str = f"{last_rcpt.get('receipt_id')} ({last_rcpt.get('timestamp')})"

        text_lines = [
            "== WITNESS STATUS ==",
            f"  trust mode:         {mode}",
            f"  capability:         {cap}",
            f"  key fingerprint:    {fpr}",
            f"  pipe reachability:  {'yes (' + PIPE_NAME + ')' if pipe_reach else 'unreachable'}",
            f"  service state:      {svc_state}",
            f"  auto-completion:    {auto_status_label}",
            f"  last receipt:       {rcpt_str}",
        ]
        return out.payload(status_data, "\n".join(text_lines))

    if action == "install":
        # W2 spec sec 4: Install is the ONE operation that requires elevation.
        # Say so in the output, print the exact elevated command, make it idempotent.
        if not service.is_elevated():
            elev_cmd = (
                r'powershell -NoProfile -ExecutionPolicy Bypass -File '
                f'"{paths.VAULT}\\dist\\witness-stage\\install-trust-windows.ps1"'
            )
            msg = (
                "REFUSED (elevation required): 'brain witness install' requires Administrator privileges.\n"
                "Install is the ONE operation that requires elevation.\n\n"
                "Run from an ELEVATED shell (Run as Administrator):\n"
                f"  {elev_cmd}\n"
            )
            print(msg, file=sys.stderr)
            return 2

        service.install_service()
        return out.payload(
            {"installed": True, "service": service.SERVICE_NAME},
            f"Installed and started witness service: {service.SERVICE_NAME}"
        )

    if action == "uninstall":
        # W2 spec sec 4: Uninstall must refuse if the anchor is missing.
        # Install is the ONE operation that requires elevation.
        if not attest.installed():
            raise BrainError("refusing uninstall: trust anchor is missing (no trust root installed)")

        service.uninstall_service()
        return out.payload(
            {"uninstalled": True, "service": service.SERVICE_NAME},
            f"Uninstalled witness service: {service.SERVICE_NAME}"
        )

    raise BrainError(f"unknown witness action: {action!r}")
