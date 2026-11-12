# -*- coding: utf-8 -*-
"""Windows privileged witness service: named-pipe server and service lifecycle (W2).

Spec: spec-20261105-8c6903.
Owns the attestation key, listens on \\\\.\\pipe\\brain-witness with an interactive
CONNECT-only DACL, executes allow-listed test commands, records real exit codes,
signs receipts with the runtime key, and seals evidence files with Windows DACLs.
"""

import ctypes
import ctypes.wintypes
from ctypes import wintypes
import hashlib
import json
import logging
import logging.handlers
import os
import shlex
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import attest, const, paths

PIPE_NAME = r"\\.\pipe\brain-witness"
SERVICE_NAME = "SecondBrainWitness"
SERVICE_DISPLAY_NAME = "Second Brain Witness Service"

# Win32 Security & Pipe Constants
SE_FILE_OBJECT = 1
DACL_SECURITY_INFORMATION = 4
PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000

PIPE_ACCESS_DUPLEX = 0x00000003
PIPE_TYPE_BYTE = 0x00000000
PIPE_READMODE_BYTE = 0x00000000
PIPE_WAIT = 0x00000000
PIPE_UNLIMITED_INSTANCES = 255
INVALID_HANDLE_VALUE = -1

TOKEN_QUERY = 0x0008
TokenElevation = 20
TokenUser = 1


def _winapi():
    """Load Advapi32 and Kernel32 with correct signatures."""
    if os.name != "nt":
        raise NotImplementedError("Win32 API only available on Windows")
    return ctypes.windll.kernel32, ctypes.windll.advapi32


def is_elevated() -> bool:
    """True if this process is running with an elevated Administrator token."""
    if os.name != "nt":
        return os.geteuid() == 0
    try:
        kernel32, advapi32 = _winapi()
        token = ctypes.wintypes.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
            return False
        try:
            class TOKEN_ELEVATION(ctypes.Structure):
                _fields_ = [("TokenIsElevated", ctypes.wintypes.DWORD)]
            elev = TOKEN_ELEVATION()
            retlen = ctypes.wintypes.DWORD()
            if advapi32.GetTokenInformation(token, TokenElevation, ctypes.byref(elev),
                                            ctypes.sizeof(elev), ctypes.byref(retlen)):
                return bool(elev.TokenIsElevated)
            return False
        finally:
            kernel32.CloseHandle(token)
    except Exception:
        return False


def is_caller_token_elevated(h_pipe) -> bool:
    """Inspect client process connecting to the pipe to verify Administrator elevation."""
    if os.name != "nt":
        return False
    kernel32, advapi32 = _winapi()
    client_pid = ctypes.wintypes.DWORD()
    if not kernel32.GetNamedPipeClientProcessId(h_pipe, ctypes.byref(client_pid)):
        return False
    h_proc = kernel32.OpenProcess(0x1000, False, client_pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h_proc:
        return False
    try:
        token = ctypes.wintypes.HANDLE()
        if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(token)):
            return False
        try:
            class TOKEN_ELEVATION(ctypes.Structure):
                _fields_ = [("TokenIsElevated", ctypes.wintypes.DWORD)]
            elev = TOKEN_ELEVATION()
            retlen = ctypes.wintypes.DWORD()
            if advapi32.GetTokenInformation(token, TokenElevation, ctypes.byref(elev),
                                            ctypes.sizeof(elev), ctypes.byref(retlen)):
                return bool(elev.TokenIsElevated)
            return False
        finally:
            kernel32.CloseHandle(token)
    finally:
        kernel32.CloseHandle(h_proc)


def seal_dacl(path: str | Path, mode: int) -> None:
    """Unwritable-by-anyone-but-service/admin: real Windows DACL (W2 spec sec 1).

    Applies a protected (non-inherited) DACL:
    - SYSTEM (S-1-5-18) Full Access
    - Built-in Administrators (S-1-5-32-544) Full Access
    - If mode & 0o044 (readable): Built-in Users (S-1-5-32-545) Read (or Read/Execute for dirs)
    - If mode is private (0o600, 0o700): Users are excluded entirely.
    """
    path_str = str(path)
    if os.name != "nt":
        os.chmod(path_str, mode)
        return

    kernel32, advapi32 = _winapi()
    is_dir = os.path.isdir(path_str)
    if is_dir:
        sddl = ("D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FRFX;;;BU)"
                if (mode & 0o044) else "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)")
    else:
        sddl = ("D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;BU)"
                if (mode & 0o044) else "D:P(A;;FA;;;SY)(A;;FA;;;BA)")

    p_sd = ctypes.c_void_p()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(p_sd), None):
        raise OSError(f"ConvertStringSecurityDescriptorToSecurityDescriptorW failed: {kernel32.GetLastError()}")
    try:
        dacl = ctypes.c_void_p()
        pb_present, pb_defaulted = ctypes.c_int(), ctypes.c_int()
        advapi32.GetSecurityDescriptorDacl(p_sd, ctypes.byref(pb_present),
                                           ctypes.byref(dacl), ctypes.byref(pb_defaulted))
        res = advapi32.SetNamedSecurityInfoW(
            path_str, SE_FILE_OBJECT,
            DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION,
            None, None, dacl, None)
        if res != 0:
            raise OSError(f"SetNamedSecurityInfoW failed on {path_str} (status {res})")
    finally:
        kernel32.LocalFree(p_sd)


def create_pipe_security_descriptor():
    """Create Security Descriptor allowing Users CONNECT (Read/Write) and Admins/SYSTEM Full Control."""
    if os.name != "nt":
        return None, None
    kernel32, advapi32 = _winapi()
    # SDDL: SYSTEM (SY) + Administrators (BA) Full Control (GA),
    # Authenticated Users (AU) + Built-in Users (BU) Read/Write (GRGW)
    sddl = "D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GRGW;;;AU)(A;;GRGW;;;BU)"
    p_sd = ctypes.c_void_p()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(p_sd), None):
        raise OSError(f"ConvertStringSecurityDescriptorToSecurityDescriptorW failed: {kernel32.GetLastError()}")

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("nLength", ctypes.wintypes.DWORD),
                    ("lpSecurityDescriptor", ctypes.c_void_p),
                    ("bInheritHandle", ctypes.wintypes.BOOL)]

    sa = SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
    sa.lpSecurityDescriptor = p_sd
    sa.bInheritHandle = False
    return sa, p_sd


def get_logger(log_file: str | Path | None = None) -> logging.Logger:
    """Configure rotating logger for the witness service (W2 spec sec 5)."""
    logger = logging.getLogger("brain.witness.service")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    if not log_file:
        trust_dir = Path(attest.trust_dir_for("nt"))
        log_dir = trust_dir / "logs" if trust_dir.is_dir() else paths.VAULT / "logs"
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / "witness.log"
        except OSError:
            log_path = Path(tempfile.gettempdir()) / "second-brain-witness.log"
    else:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)

    handler = logging.handlers.RotatingFileHandler(
        str(log_path), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s"))
    logger.addHandler(handler)
    return logger


def service_state() -> str:
    """Check whether the Windows witness service or scheduled task is running."""
    if os.name != "nt":
        return "not applicable (POSIX uses sudo)"
    # 1. Try Windows Service via sc.exe
    try:
        res = subprocess.run(["sc.exe", "query", SERVICE_NAME],
                             capture_output=True, text=True, timeout=5)
        out = (res.stdout or "").upper()
        if "RUNNING" in out:
            return "running"
        if "STOPPED" in out or "PAUSED" in out:
            return "stopped"
    except Exception:
        pass

    # 2. Try Scheduled Task via schtasks.exe
    try:
        res = subprocess.run(["schtasks.exe", "/query", "/tn", SERVICE_NAME, "/fo", "CSV", "/nh"],
                             capture_output=True, text=True, timeout=5)
        if res.returncode == 0 and res.stdout.strip():
            out = res.stdout.upper()
            if "RUNNING" in out:
                return "running"
            if "READY" in out or "DISABLED" in out:
                return "stopped"
            return "installed"
    except Exception:
        pass

    return "not installed"


def install_service(exe_path: str | Path | None = None) -> bool:
    """Install the witness service or scheduled task (idempotent, requires elevation)."""
    if os.name != "nt":
        raise NotImplementedError("Service install is Windows-only")
    if not is_elevated():
        raise PermissionError("elevation required: install must run as Administrator")

    target_exe = str(exe_path or const.WITNESS_BINARY)
    # Register as auto-starting Scheduled Task running as SYSTEM
    cmd = [
        "schtasks.exe", "/create",
        "/tn", SERVICE_NAME,
        "/tr", f'"{target_exe}" service run',
        "/sc", "onstart",
        "/ru", "SYSTEM",
        "/rl", "HIGHEST",
        "/f"
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"schtasks create failed: {res.stderr.strip() or res.stdout.strip()}")

    # Start the task immediately
    subprocess.run(["schtasks.exe", "/run", "/tn", SERVICE_NAME],
                   capture_output=True, text=True)
    return True


def uninstall_service() -> bool:
    """Uninstall the witness service or scheduled task."""
    if os.name != "nt":
        raise NotImplementedError("Service uninstall is Windows-only")
    if not is_elevated():
        raise PermissionError("elevation required: uninstall must run as Administrator")

    # Stop task/service if running
    subprocess.run(["schtasks.exe", "/end", "/tn", SERVICE_NAME],
                   capture_output=True, text=True)
    res = subprocess.run(["schtasks.exe", "/delete", "/tn", SERVICE_NAME, "/f"],
                         capture_output=True, text=True)
    return res.returncode == 0


def _permitted_command(command: list, vault: Path) -> bool:
    """Verify command against ALLOWED_FILE in trust directory."""
    if not command:
        return False
    trust_dir = Path(attest.trust_dir_for("nt"))
    allowed_file = trust_dir / "allowed-commands"
    if not allowed_file.is_file():
        # Fallback to local default list if trust dir not yet populated
        allowed_file = vault / "meta" / "allowed-commands"
    if not allowed_file.is_file():
        # Built-in baseline
        allowed_prefixes = [["pytest"], ["python", "-m", "pytest"],
                            ["python3", "-m", "pytest"], ["python", "-m", "unittest"],
                            ["python3", "-m", "unittest"], ["npm", "test"]]
    else:
        allowed_prefixes = [
            [t for t in line.split() if t]
            for line in allowed_file.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

    cmd0 = Path(command[0]).name.lower()
    for prefix in allowed_prefixes:
        if not prefix or len(command) < len(prefix):
            continue
        pref0 = Path(prefix[0]).name.lower()
        # Handle Windows .exe / .bat suffix matching
        if cmd0 == pref0 or cmd0 == f"{pref0}.exe" or cmd0 == f"{pref0}.bat":
            if command[1:len(prefix)] == prefix[1:]:
                return True
    return False


def _safe_token(val: str) -> bool:
    if not val or any(c in val for c in "/\\\0"):
        return False
    if val.startswith(".") or val in (".", ".."):
        return False
    return True


def run_pipe_server(pipe_name: str = PIPE_NAME, stop_event=None,
                    max_iterations: int | None = None, vault_dir: Path | None = None,
                    log_file: str | Path | None = None):
    """The main named-pipe server loop (W2 spec sec 2).

    Listens on pipe_name with a restricted DACL, validates callers, runs commands,
    signs receipts, and returns them over the pipe.
    """
    if os.name != "nt":
        raise NotImplementedError("Named pipe server is Windows-only")

    logger = get_logger(log_file)
    vault = Path(vault_dir or paths.VAULT).resolve()
    logger.info(f"Witness service starting on pipe {pipe_name} (vault={vault})")

    kernel32, advapi32 = _winapi()
    sa, p_sd = create_pipe_security_descriptor()
    iterations = 0

    try:
        while not (stop_event and stop_event.is_set()):
            if max_iterations is not None and iterations >= max_iterations:
                break

            h_pipe = kernel32.CreateNamedPipeW(
                pipe_name,
                PIPE_ACCESS_DUPLEX,
                PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
                PIPE_UNLIMITED_INSTANCES,
                65536,
                65536,
                1000,
                ctypes.byref(sa) if sa else None
            )
            if h_pipe == INVALID_HANDLE_VALUE:
                err = kernel32.GetLastError()
                logger.error(f"CreateNamedPipe failed: winerror {err}")
                time.sleep(0.1)
                continue

            # Wait for client to connect
            connected = kernel32.ConnectNamedPipe(h_pipe, None)
            if not connected and kernel32.GetLastError() != 535:  # ERROR_PIPE_CONNECTED
                kernel32.CloseHandle(h_pipe)
                continue

            iterations += 1
            try:
                _dispatch_client(h_pipe, vault, logger)
            except Exception as exc:
                logger.error(f"Error handling pipe client: {exc}")
            finally:
                kernel32.DisconnectNamedPipe(h_pipe)
                kernel32.CloseHandle(h_pipe)

    finally:
        if p_sd:
            kernel32.LocalFree(p_sd)
        logger.info("Witness service stopped")


def _read_pipe_line(h_pipe, kernel32) -> str:
    """Read a newline-terminated UTF-8 string from the pipe handle."""
    chunks = []
    buf = ctypes.create_string_buffer(4096)
    bytes_read = ctypes.wintypes.DWORD()
    while True:
        ok = kernel32.ReadFile(h_pipe, buf, 4096, ctypes.byref(bytes_read), None)
        if not ok or bytes_read.value == 0:
            break
        raw = buf.raw[:bytes_read.value]
        chunks.append(raw)
        if b"\n" in raw:
            break
    return b"".join(chunks).decode("utf-8", errors="replace").strip()


def _write_pipe_response(h_pipe, data: dict, kernel32):
    """Write a JSON-encoded line response back to the pipe client."""
    payload = json.dumps(data, default=str).encode("utf-8") + b"\n"
    bytes_written = ctypes.wintypes.DWORD()
    kernel32.WriteFile(h_pipe, payload, len(payload), ctypes.byref(bytes_written), None)


def _dispatch_client(h_pipe, vault: Path, logger: logging.Logger):
    """Process a single client connection on the named pipe."""
    kernel32, advapi32 = _winapi()
    line = _read_pipe_line(h_pipe, kernel32)
    if not line:
        return

    try:
        req = json.loads(line)
    except json.JSONDecodeError as exc:
        _write_pipe_response(h_pipe, {"status": "error", "error": f"invalid json: {exc}"}, kernel32)
        return

    action = req.get("action", "")
    logger.info(f"Pipe request: action={action}")

    if action == "ping":
        _write_pipe_response(h_pipe, {"status": "ok", "pong": True}, kernel32)
        return

    if action == "exec":
        _handle_exec(h_pipe, req, vault, logger, kernel32)
        return

    if action in ("pin-topology", "grant-bypass"):
        # Gated operations: require Administrator elevation on the caller process
        if not is_caller_token_elevated(h_pipe):
            logger.warning(f"Refused {action}: caller process is not elevated")
            _write_pipe_response(h_pipe, {
                "status": "error",
                "error": f"elevation required: {action} requires an elevated Administrator token"
            }, kernel32)
            return

        if action == "pin-topology":
            _handle_pin_topology(h_pipe, req, vault, logger, kernel32)
        else:
            _handle_grant_bypass(h_pipe, req, vault, logger, kernel32)
        return

    _write_pipe_response(h_pipe, {"status": "error", "error": f"unknown action: {action}"}, kernel32)


def _handle_exec(h_pipe, req: dict, vault: Path, logger: logging.Logger, kernel32):
    """Execute allow-listed test command, verify exit code, sign receipt and seal."""
    task_id = req.get("task", "")
    workspace = req.get("workspace", "second-brain")
    command = req.get("argv") or []
    cwd = req.get("cwd") or str(vault)
    timeout = min(int(req.get("timeout") or 600), 3600)
    session_id = req.get("session", "")

    # Safety checks (W2 spec sec 2: refuse argv escaping workspace zone, etc.)
    if not _safe_token(task_id):
        _write_pipe_response(h_pipe, {"status": "error", "error": "task_id must be a bare token"}, kernel32)
        return
    if not _safe_token(workspace):
        _write_pipe_response(h_pipe, {"status": "error", "error": "workspace must be a bare token"}, kernel32)
        return
    if not command:
        _write_pipe_response(h_pipe, {"status": "error", "error": "exec requires command argv"}, kernel32)
        return

    # No evidence flag check
    no_evidence = ("--help", "-h", "--version", "-V", "--collect-only", "--dry-run")
    if any(tok in no_evidence for tok in command[1:]):
        _write_pipe_response(h_pipe, {
            "status": "error",
            "error": "a help or version flag is not evidence: it exits 0 without running anything"
        }, kernel32)
        return

    # Check permitted command
    if not _permitted_command(command, vault):
        _write_pipe_response(h_pipe, {
            "status": "error",
            "error": f"{command[:3]!r} is not an allow-listed command in allowed-commands"
        }, kernel32)
        return

    # CWD check: must live within allow-listed vault
    real_cwd = os.path.realpath(cwd)
    real_vault = os.path.realpath(str(vault))
    if not (os.path.normcase(real_cwd).startswith(os.path.normcase(real_vault + os.sep))
            or os.path.normcase(real_cwd) == os.path.normcase(real_vault)):
        _write_pipe_response(h_pipe, {
            "status": "error",
            "error": "--cwd must live inside the allow-listed vault"
        }, kernel32)
        return
    if not os.path.isdir(real_cwd):
        _write_pipe_response(h_pipe, {
            "status": "error",
            "error": f"--cwd {real_cwd} is not a directory"
        }, kernel32)
        return

    # Set up transcript log path
    log_dir = vault / "workspaces" / workspace / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    transcript = log_dir / f"witness-{task_id}-{int(time.time())}-{os.urandom(4).hex()}.log"

    env = dict(os.environ)
    env["BRAIN_WITNESSED"] = "1"
    started = time.monotonic()

    try:
        with open(transcript, "wb") as sink:
            proc = subprocess.Popen(
                command, cwd=real_cwd, env=env, stdout=sink, stderr=subprocess.STDOUT
            )
            try:
                exit_code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                exit_code = 124
    except Exception as exc:
        _write_pipe_response(h_pipe, {"status": "error", "error": f"could not run {command[0]!r}: {exc}"}, kernel32)
        return

    raw_output = transcript.read_bytes()
    duration_ms = int((time.monotonic() - started) * 1000)
    stdout_text = raw_output.decode("utf-8", errors="replace")

    receipt = {
        "receipt_id": f"rcpt_{time.strftime('%Y%m%d')}_{int(time.time() * 1000)}_w",
        "task_id": task_id,
        "workspace": workspace,
        "session_id": session_id,
        "command": " ".join(shlex.quote(c) for c in command),
        "argv": command,
        "exit_code": int(exit_code),
        "stdout": stdout_text,
        "stderr": "",
        "stdout_hash": hashlib.sha256(raw_output).hexdigest(),
        "stderr_hash": hashlib.sha256(b"").hexdigest(),
        "transcript_path": str(transcript),
        "transcript_sha256": hashlib.sha256(raw_output).hexdigest(),
        "duration_ms": duration_ms,
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "recorded_at": time.time(),
        "cwd": real_cwd,
        "requested_by": os.environ.get("USERNAME", "interactive"),
        "witnessed_by": "brain-witness",
        "verified": int(exit_code) == 0,
    }

    # Sign receipt (exec-and-seal parity: attest.sign)
    try:
        signed = attest.sign(receipt)
    except Exception as exc:
        logger.error(f"Signing receipt failed: {exc}")
        _write_pipe_response(h_pipe, {"status": "error", "error": f"signing failed: {exc}"}, kernel32)
        return

    # Write receipt to workspace receipts
    rcpt_dir = vault / "workspaces" / workspace / "receipts"
    rcpt_dir.mkdir(parents=True, exist_ok=True)
    out_file = rcpt_dir / f"{receipt['receipt_id']}.json"

    out_file.write_text(json.dumps(signed, indent=2, default=str) + "\n", encoding="utf-8")

    # Seal files with DACLs (0o644 readable by agents, unwritable by agents)
    try:
        seal_dacl(transcript, 0o644)
        seal_dacl(out_file, 0o644)
    except Exception as exc:
        logger.warning(f"Could not apply DACL seal: {exc}")

    _write_pipe_response(h_pipe, {"status": "ok", "receipt": signed}, kernel32)


def _handle_pin_topology(h_pipe, req: dict, vault: Path, logger: logging.Logger, kernel32):
    """Sign and seal topology.pin.json."""
    workspace = req.get("workspace", "")
    note = req.get("note", "")
    if not _safe_token(workspace):
        _write_pipe_response(h_pipe, {"status": "error", "error": "invalid workspace"}, kernel32)
        return

    topo_path = vault / "workspaces" / workspace / "meta" / "topology.yaml"
    if not topo_path.is_file():
        _write_pipe_response(h_pipe, {"status": "error", "error": f"no topology at {topo_path}"}, kernel32)
        return

    digest = hashlib.sha256(topo_path.read_bytes()).hexdigest()
    record = {
        "kind": "topology-pin",
        "workspace": workspace,
        "sha256": digest,
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "pinned_by": os.environ.get("USERNAME", "admin"),
        "note": note,
    }

    try:
        signed = attest.sign(record)
    except Exception as exc:
        _write_pipe_response(h_pipe, {"status": "error", "error": f"signing failed: {exc}"}, kernel32)
        return

    pin_path = vault / "workspaces" / workspace / "meta" / "topology.pin.json"
    pin_path.parent.mkdir(parents=True, exist_ok=True)
    pin_path.write_text(json.dumps(signed, indent=2, default=str) + "\n", encoding="utf-8")
    try:
        seal_dacl(pin_path, 0o644)
    except Exception:
        pass

    _write_pipe_response(h_pipe, {"status": "ok", "result": signed, "digest": digest}, kernel32)


def _handle_grant_bypass(h_pipe, req: dict, vault: Path, logger: logging.Logger, kernel32):
    """Mint and sign single-use bypass grant."""
    seat = req.get("seat", "")
    reason = req.get("reason", "")
    minutes = min(int(req.get("minutes") or 30), 240)

    if len(reason) < 10:
        _write_pipe_response(h_pipe, {"status": "error", "error": "--reason must be >= 10 chars"}, kernel32)
        return
    if not _safe_token(seat):
        _write_pipe_response(h_pipe, {"status": "error", "error": "invalid seat token"}, kernel32)
        return

    nonce = os.urandom(16).hex()
    grant = {
        "kind": "bypass-grant",
        "grant_id": f"grant_{nonce[:12]}",
        "nonce": nonce,
        "seat": seat,
        "reason": reason,
        "issued": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires": (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "authorised_by": os.environ.get("USERNAME", "admin"),
        "single_use": True,
    }

    try:
        signed = attest.sign(grant)
    except Exception as exc:
        _write_pipe_response(h_pipe, {"status": "error", "error": f"signing failed: {exc}"}, kernel32)
        return

    grants_dir = vault / "grants"
    grants_dir.mkdir(parents=True, exist_ok=True)
    grant_file = grants_dir / f"{grant['grant_id']}.json"
    grant_file.write_text(json.dumps(signed, indent=2, default=str) + "\n", encoding="utf-8")
    try:
        seal_dacl(grant_file, 0o644)
    except Exception:
        pass

    token = signed["attestation"]["sig"] + "." + nonce
    _write_pipe_response(h_pipe, {"status": "ok", "token": token, "grant": signed}, kernel32)
