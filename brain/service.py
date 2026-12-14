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
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid

import yaml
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
        advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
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


def is_caller_token_valid(h_pipe) -> bool:
    """Verify client process connecting to the pipe has an active, valid token."""
    if os.name != "nt":
        return True
    try:
        kernel32, advapi32 = _winapi()
        client_pid = ctypes.wintypes.DWORD()
        if not kernel32.GetNamedPipeClientProcessId(h_pipe, ctypes.byref(client_pid)):
            return False
        if client_pid.value == 0:
            return False
        h_proc = kernel32.OpenProcess(0x1000, False, client_pid)
        if not h_proc:
            return False
        try:
            token = ctypes.wintypes.HANDLE()
            advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
            if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(token)):
                return False
            kernel32.CloseHandle(token)
            return True
        finally:
            kernel32.CloseHandle(h_proc)
    except Exception:
        return False


def get_caller_identity_and_token(h_pipe):
    """Retrieve caller's username and duplicated primary token from named pipe client."""
    if os.name != "nt":
        return os.environ.get("USERNAME", "interactive"), None
    try:
        kernel32, advapi32 = _winapi()
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        client_pid = ctypes.wintypes.DWORD()
        if not kernel32.GetNamedPipeClientProcessId(h_pipe, ctypes.byref(client_pid)):
            return os.environ.get("USERNAME", "interactive"), None
        h_proc = kernel32.OpenProcess(0x1000 | 0x0400, False, client_pid)
        if not h_proc:
            h_proc = kernel32.OpenProcess(0x1000, False, client_pid)
        if not h_proc:
            return os.environ.get("USERNAME", "interactive"), None
        token = wintypes.HANDLE()
        try:
            advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
            if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY | 0x0002 | 0x0004, ctypes.byref(token)):
                if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(token)):
                    return os.environ.get("USERNAME", "interactive"), None
            # Resolve username via GetTokenInformation + LookupAccountSidW
            user_str = ""
            try:
                cb = wintypes.DWORD()
                advapi32.GetTokenInformation(token, TokenUser, None, 0, ctypes.byref(cb))
                if cb.value > 0:
                    buf = ctypes.create_string_buffer(cb.value)
                    if advapi32.GetTokenInformation(token, TokenUser, buf, cb.value, ctypes.byref(cb)):
                        class SID_AND_ATTRIBUTES(ctypes.Structure):
                            _fields_ = [('Sid', ctypes.c_void_p), ('Attributes', wintypes.DWORD)]
                        class TOKEN_USER(ctypes.Structure):
                            _fields_ = [('User', SID_AND_ATTRIBUTES)]
                        tu = TOKEN_USER.from_buffer_copy(buf.raw)
                        name_buf = ctypes.create_unicode_buffer(256)
                        cch_name = wintypes.DWORD(256)
                        dom_buf = ctypes.create_unicode_buffer(256)
                        cch_dom = wintypes.DWORD(256)
                        sid_use = wintypes.DWORD()
                        advapi32.LookupAccountSidW.argtypes = [
                            wintypes.LPCWSTR, ctypes.c_void_p, wintypes.LPWSTR,
                            ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR,
                            ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)
                        ]
                        if advapi32.LookupAccountSidW(None, tu.User.Sid, name_buf, ctypes.byref(cch_name),
                                                      dom_buf, ctypes.byref(cch_dom), ctypes.byref(sid_use)):
                            user_str = f"{dom_buf.value}\\{name_buf.value}" if dom_buf.value else name_buf.value
            except Exception:
                pass
            if not user_str:
                user_str = os.environ.get("USERNAME", "interactive")

            primary = wintypes.HANDLE()
            advapi32.DuplicateTokenEx.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
                ctypes.c_int, ctypes.c_int, ctypes.POINTER(wintypes.HANDLE)
            ]
            if advapi32.DuplicateTokenEx(token, 0x02000000, None, 2, 1, ctypes.byref(primary)):
                return user_str, primary
            return user_str, None
        finally:
            if token and token.value:
                kernel32.CloseHandle(token)
            kernel32.CloseHandle(h_proc)
    except Exception:
        return os.environ.get("USERNAME", "interactive"), None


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
    """Create Security Descriptor allowing Users CONNECT (0x12019b) and Admins/SYSTEM Full Control."""
    if os.name != "nt":
        return None, None
    kernel32, advapi32 = _winapi()
    # SDDL: SYSTEM (SY) + Administrators (BA) Full Control (GA),
    # Interactive Users (IU) + Authenticated Users (AU) CONNECT-only (0x12019b = Read/Write minus CreatePipeInstance)
    sddl = "D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;0x12019b;;;IU)(A;;0x12019b;;;AU)"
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


def install_service(exe_path: str | Path | None = None, service_account: str = "sb-witness") -> bool:
    """Install the witness service or scheduled task (idempotent, requires elevation)."""
    if os.name != "nt":
        raise NotImplementedError("Service install is Windows-only")
    if not is_elevated():
        raise PermissionError("elevation required: install must run as Administrator")

    target_exe = str(exe_path or const.WITNESS_BINARY)
    # Register as auto-starting Scheduled Task running as dedicated service account
    cmd = [
        "schtasks.exe", "/create",
        "/tn", SERVICE_NAME,
        "/tr", f'"{target_exe}" service run',
        "/sc", "onstart",
        "/ru", service_account,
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

    # Stop task/service if running
    subprocess.run(["schtasks.exe", "/end", "/tn", SERVICE_NAME],
                   capture_output=True, text=True)
    res = subprocess.run(["schtasks.exe", "/delete", "/tn", SERVICE_NAME, "/f"],
                         capture_output=True, text=True)
    return res.returncode == 0


def _permitted_command(command: list, vault: Path) -> bool:
    """Verify command against ALLOWED_FILE in trust directory against FIXED_PATH only."""
    import shutil
    if not command:
        return False
    trust_dir = Path(attest.trust_dir_for("nt"))
    allowed_file = trust_dir / "allowed-commands"
    if not allowed_file.is_file():
        # Fail closed: no fallback to vault/meta/allowed-commands or built-in defaults
        return False

    allowed_prefixes = [
        [t for t in line.split() if t]
        for line in allowed_file.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not allowed_prefixes:
        return False

    fixed_path = const.fixed_path_for("nt")
    fixed_dirs = [os.path.realpath(d) for d in fixed_path.split(os.pathsep) if d]

    found_cmd = shutil.which(command[0], path=fixed_path)
    if not found_cmd:
        return False
    resolved_cmd = os.path.realpath(found_cmd)
    # Must reside strictly within FIXED_PATH directories
    if not any(
        os.path.normcase(resolved_cmd).startswith(os.path.normcase(d + os.sep))
        or os.path.normcase(resolved_cmd) == os.path.normcase(d)
        for d in fixed_dirs
    ):
        return False

    for prefix in allowed_prefixes:
        if not prefix or len(command) < len(prefix):
            continue
        found_pref = shutil.which(prefix[0], path=fixed_path)
        if not found_pref:
            continue
        if os.path.realpath(found_pref) == resolved_cmd and command[1:len(prefix)] == prefix[1:]:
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
    kernel32.FlushFileBuffers(h_pipe)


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

    if action == "mint-session-grant":
        _handle_mint_session_grant(h_pipe, req, vault, logger, kernel32)
        return

    if action == "revoke-session-grant":
        if not is_caller_token_valid(h_pipe):
            _write_pipe_response(h_pipe, {"status": "error",
                                          "error": "invalid caller process token"}, kernel32)
            return
        _handle_revoke_session_grant(h_pipe, req, vault, logger, kernel32)
        return

    if action in ("attest-decision", "mint-council-mandate"):
        # Crypto-gated, never elevation-gated: the inputs must already be attested,
        # so any agent may ask — and the witness refuses unless the chain holds.
        if action == "attest-decision":
            _handle_attest_decision(h_pipe, req, vault, logger, kernel32)
        else:
            _handle_mint_council_mandate(h_pipe, req, vault, logger, kernel32)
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


_SESSION_GRANT_ID_RE = re.compile(r"^session_[0-9a-f]{16}$")
_TASK_ID_RE = re.compile(r"^t-[0-9]{8}-[0-9a-f]{6}$")


def _canonical_seat(value: str) -> str:
    raw = str(value or "").strip().lower()
    return const.AGENT_ALIASES.get(raw, raw)


def _read_record_frontmatter(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    try:
        end = next(index for index, line in enumerate(lines[1:], start=1)
                   if line.strip() == "---")
    except StopIteration:
        return {}
    try:
        data = yaml.safe_load("\n".join(lines[1:end])) or {}
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _workspace_squad_roles(path: Path):
    """Resolve configured squad roles, including the project's legacy role aliases."""
    if not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(data, dict):
        return {}
    roles = dict(const.DEFAULT_SQUAD_ROLES)
    raw_roles = data.get("roles") or {}
    if not isinstance(raw_roles, dict):
        return {}
    aliases = {"lead": "orchestrator", "qa": "tester"}
    for raw_role, agent in raw_roles.items():
        role_name = aliases.get(str(raw_role), str(raw_role))
        if role_name in const.SQUAD_ROLES and agent:
            roles[role_name] = _canonical_seat(agent)
    return roles


def _verify_session_grant_proof(vault: Path, workspace: str, seat: str,
                                role: str, task_id: str) -> tuple[bool, str]:
    """Check on-disk assignment, role authority, review state and mint flood cap."""
    from . import grants

    workspace = str(workspace or "").strip()
    seat = _canonical_seat(seat)
    role = str(role or "").strip()
    task_id = str(task_id or "").strip()
    if role == "orchestrator":
        return False, "orchestrator session grants require Administrator elevation"
    if role not in const.ROLES:
        return False, f"unknown role {role!r}"
    if not (_safe_token(workspace) and _safe_token(seat)
            and _TASK_ID_RE.fullmatch(task_id)):
        return False, "workspace, canonical seat or task_id is invalid"

    workspace_root = Path(vault) / "workspaces" / workspace
    task_path = workspace_root / "tasks" / f"{task_id}.md"
    if not task_path.is_file():
        return False, f"task {task_id} does not exist in workspace {workspace}"
    task = _read_record_frontmatter(task_path)
    task_status = str(task.get("status") or "")

    assigned = _canonical_seat(task.get("agent")) == seat
    if not assigned:
        sessions_dir = workspace_root / "sessions"
        for path in sessions_dir.glob("*.md") if sessions_dir.is_dir() else ():
            session = _read_record_frontmatter(path)
            if (str(session.get("status") or "") == "active"
                    and str(session.get("task_id") or "") == task_id
                    and _canonical_seat(session.get("agent")) == seat):
                assigned = True
                break
    if not assigned:
        return False, f"seat {seat!r} is not assigned to task {task_id}"

    council_elected = False
    decision_path = workspace_root / "deliberation" / task_id / "decision.json"
    try:
        decision = json.loads(decision_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        decision = None
    if (isinstance(decision, dict)
            and decision.get("status") == "AUTHORIZED"
            and str(decision.get("task_id") or "") == task_id
            and attest.verify(decision) == attest.VERIFIED):
        elected_roles = decision.get("elected_roles")
        if isinstance(elected_roles, dict):
            elected_role = next((str(value) for agent, value in elected_roles.items()
                                 if _canonical_seat(agent) == seat), "")
            if elected_role:
                if elected_role != role:
                    return False, (f"AUTHORIZED council decision elects {seat} as "
                                   f"{elected_role}, not {role}")
                council_elected = True

    if not council_elected:
        squad_roles = _workspace_squad_roles(
            workspace_root / "meta" / const.SQUAD_FILE)
        if isinstance(squad_roles, dict):
            assigned_roles = [str(role_name) for role_name, agent in squad_roles.items()
                              if _canonical_seat(agent) == seat]
        else:
            assigned_roles = []
        if assigned_roles:
            if role not in assigned_roles:
                return False, f"squad.yaml assigns {seat} to {assigned_roles[0]}, not {role}"
        elif const.AGENT_ROLES.get(seat) != role:
            return False, f"role {role!r} is not authorized for seat {seat!r}"

    if role == "reviewer" and not council_elected and task_status != "review":
        return False, f"reviewer grants require task status 'review', got {task_status!r}"

    live = 0
    grants_dir = Path(vault) / "grants"
    for path in grants_dir.glob("session_*.json") if grants_dir.is_dir() else ():
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (not isinstance(record, dict)
                or str(record.get("kind") or "") != grants.SESSION_KIND
                or str(record.get("workspace") or "") != workspace
                or str(record.get("task_id") or "") != task_id
                or _canonical_seat(record.get("seat")) != seat):
            continue
        expires = str(record.get("expires") or "")
        try:
            expired = datetime.strptime(expires, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc) <= datetime.now(timezone.utc)
        except ValueError:
            expired = False  # malformed live records count against the anti-flood cap
        if not expired:
            live += 1
    if live >= grants.SESSION_MAX_LIVE_PER_SEAT:
        return False, (f"{live} live session grants already exist for "
                       f"({workspace}, {task_id}, {seat}); the maximum is "
                       f"{grants.SESSION_MAX_LIVE_PER_SEAT}")
    return True, ""


def _handle_mint_session_grant(h_pipe, req: dict, vault: Path,
                               logger: logging.Logger, kernel32):
    from . import grants

    seat = _canonical_seat(req.get("seat", ""))
    role = str(req.get("role") or "").strip()
    workspace = str(req.get("workspace") or "").strip()
    task_id = str(req.get("task_id") or "").strip()
    token_hash = str(req.get("token_hash") or "")
    ttl_raw = req.get("ttl_seconds")
    try:
        if isinstance(ttl_raw, bool) or not isinstance(ttl_raw, (str, int)):
            ttl_seconds = 0
        else:
            ttl_seconds = int(ttl_raw or 0)
    except (TypeError, ValueError):
        ttl_seconds = 0
    if (not _safe_token(workspace) or not _safe_token(seat)
            or not _TASK_ID_RE.fullmatch(task_id)):
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": "invalid workspace, seat or task_id"}, kernel32)
        return
    ok, why = grants.validate_session_grant_mint(
        seat, role, workspace, token_hash, ttl_seconds)
    if not ok:
        _write_pipe_response(h_pipe, {"status": "error", "error": why}, kernel32)
        return

    if not is_caller_token_elevated(h_pipe):
        if not is_caller_token_valid(h_pipe):
            _write_pipe_response(h_pipe, {"status": "error",
                                          "error": "invalid caller process token"}, kernel32)
            return
        ok, why = _verify_session_grant_proof(vault, workspace, seat, role, task_id)
        if not ok:
            _write_pipe_response(h_pipe, {"status": "error", "error": why}, kernel32)
            return

    now = datetime.now(timezone.utc)
    try:
        pid = int(req.get("pid") or 0)
    except (TypeError, ValueError):
        _write_pipe_response(h_pipe, {"status": "error", "error": "pid must be an integer"}, kernel32)
        return
    record = {
        "kind": grants.SESSION_KIND,
        "grant_id": f"session_{os.urandom(8).hex()}",
        "token_hash": token_hash,
        "seat": seat,
        "role": role,
        "workspace": workspace,
        "task_id": task_id,
        "pid": pid,
        "session_id": str(req.get("session_id") or ""),
        "issued": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires": (now + timedelta(seconds=ttl_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "minted_by": "witness",
    }
    try:
        signed = attest.sign(record)
        grants_dir = Path(vault) / "grants"
        grants_dir.mkdir(parents=True, exist_ok=True)
        seal_dacl(grants_dir, 0o755)
        grant_file = grants_dir / f"{record['grant_id']}.json"
        grant_file.write_text(json.dumps(signed, indent=2, default=str) + "\n",
                              encoding="utf-8")
        seal_dacl(grant_file, 0o644)
    except Exception as exc:
        try:
            grant_file.unlink(missing_ok=True)
        except (UnboundLocalError, OSError):
            pass
        logger.error("Failed to write session grant: %s", exc, exc_info=True)
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": f"could not seal session grant: {exc}"}, kernel32)
        return
    _write_pipe_response(h_pipe, {"status": "ok", "grant": signed}, kernel32)


def _handle_revoke_session_grant(h_pipe, req: dict, vault: Path,
                                 logger: logging.Logger, kernel32):
    grant_id = str(req.get("grant_id") or "").strip()
    if not _SESSION_GRANT_ID_RE.fullmatch(grant_id):
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": "grant_id must be a session_<16-hex> id"}, kernel32)
        return
    grants_dir = Path(vault) / "grants"
    live = grants_dir / f"{grant_id}.json"
    used_dir = grants_dir / "used"
    used = used_dir / f"{grant_id}.json"
    if not live.is_file():
        _write_pipe_response(h_pipe, {"status": "ok",
                                      "result": {"grant_id": grant_id,
                                                 "already_revoked": True}}, kernel32)
        return
    try:
        used_dir.mkdir(parents=True, exist_ok=True)
        seal_dacl(used_dir, 0o700)
        os.replace(live, used)
        seal_dacl(used, 0o600)
    except Exception as exc:
        logger.error("Failed to revoke session grant %s: %s", grant_id, exc,
                     exc_info=True)
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": f"could not revoke session grant: {exc}"}, kernel32)
        return
    _write_pipe_response(h_pipe, {"status": "ok",
                                  "result": {"grant_id": grant_id,
                                             "already_revoked": False}}, kernel32)


def _create_process_as_user(h_token, argv: list, cwd: str, env: dict, sink_file):
    """Execute process as the user of h_token using CreateProcessAsUserW."""
    import msvcrt
    kernel32, advapi32 = _winapi()
    h_file = msvcrt.get_osfhandle(sink_file.fileno())
    kernel32.SetHandleInformation(h_file, 1, 1)  # HANDLE_FLAG_INHERIT = 1

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ('cb', wintypes.DWORD), ('lpReserved', wintypes.LPWSTR), ('lpDesktop', wintypes.LPWSTR),
            ('lpTitle', wintypes.LPWSTR), ('dwX', wintypes.DWORD), ('dwY', wintypes.DWORD),
            ('dwXSize', wintypes.DWORD), ('dwYSize', wintypes.DWORD), ('dwXCountChars', wintypes.DWORD),
            ('dwYCountChars', wintypes.DWORD), ('dwFillAttribute', wintypes.DWORD), ('dwFlags', wintypes.DWORD),
            ('wShowWindow', wintypes.WORD), ('cbReserved2', wintypes.WORD), ('lpReserved2', ctypes.c_void_p),
            ('hStdInput', wintypes.HANDLE), ('hStdOutput', wintypes.HANDLE), ('hStdError', wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ('hProcess', wintypes.HANDLE), ('hThread', wintypes.HANDLE),
            ('dwProcessId', wintypes.DWORD), ('dwThreadId', wintypes.DWORD)
        ]

    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    si.dwFlags = 0x00000100  # STARTF_USESTDHANDLES
    si.hStdOutput = wintypes.HANDLE(h_file)
    si.hStdError = wintypes.HANDLE(h_file)
    pi = PROCESS_INFORMATION()

    advapi32.CreateProcessAsUserW.argtypes = [
        wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPWSTR,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
        wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
        ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION)
    ]
    cmd_str = subprocess.list2cmdline(argv)
    cmd_buf = ctypes.create_unicode_buffer(cmd_str)
    ret = advapi32.CreateProcessAsUserW(
        h_token, None, cmd_buf, None, None, True, 0, None, cwd,
        ctypes.byref(si), ctypes.byref(pi)
    )
    if not ret:
        raise OSError(f"CreateProcessAsUserW failed: {kernel32.GetLastError()}")
    kernel32.CloseHandle(pi.hThread)

    class _WinProcess:
        def __init__(self, h_proc):
            self.h_proc = h_proc

        def wait(self, timeout=None):
            ms = int(timeout * 1000) if timeout else 0xFFFFFFFF
            res = kernel32.WaitForSingleObject(self.h_proc, ms)
            if res == 258:  # WAIT_TIMEOUT
                raise subprocess.TimeoutExpired(argv, timeout)
            code = wintypes.DWORD()
            kernel32.GetExitCodeProcess(self.h_proc, ctypes.byref(code))
            kernel32.CloseHandle(self.h_proc)
            return code.value

        def kill(self):
            kernel32.TerminateProcess(self.h_proc, 1)

    return _WinProcess(pi.hProcess)


def _handle_exec(h_pipe, req: dict, vault: Path, logger: logging.Logger, kernel32):
    """Execute allow-listed test command, verify exit code, sign receipt and seal."""
    try:
        _handle_exec_inner(h_pipe, req, vault, logger, kernel32)
    except Exception as exc:
        logger.error(f"FATAL in _handle_exec: {exc}", exc_info=True)
        _write_pipe_response(h_pipe, {"status": "error", "error": f"internal server error: {exc}"}, kernel32)


def _handle_exec_inner(h_pipe, req: dict, vault: Path, logger: logging.Logger, kernel32):
    # Validate caller token (partials)
    if not is_caller_token_valid(h_pipe):
        _write_pipe_response(h_pipe, {"status": "error", "error": "invalid caller process token"}, kernel32)
        return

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

    # Argv path escape checks (partials): examine parameters in command[1:]
    for arg in command[1:]:
        parts = arg.replace("\\", "/").split("/")
        if ".." in parts:
            _write_pipe_response(h_pipe, {"status": "error", "error": "argv escapes workspace zone (path traversal)"}, kernel32)
            return
        try:
            p = Path(arg)
            if p.is_absolute():
                norm_p = os.path.normcase(str(p.resolve()))
                norm_v = os.path.normcase(str(vault.resolve()))
                if not (norm_p == norm_v or norm_p.startswith(norm_v + os.sep)):
                    _write_pipe_response(h_pipe, {"status": "error", "error": f"argv escapes workspace zone: {arg}"}, kernel32)
                    return
        except Exception:
            pass

    # Retrieve caller identity and token for execution drop (B2, B6)
    caller_id, primary_token = get_caller_identity_and_token(h_pipe)

    # Set up transcript log path
    log_dir = vault / "workspaces" / workspace / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    transcript = log_dir / f"witness-{task_id}-{int(time.time())}-{os.urandom(4).hex()}.log"

    env = dict(os.environ)
    env["BRAIN_WITNESSED"] = "1"
    started = time.monotonic()
    ran, error = True, ""

    try:
        with open(transcript, "wb") as sink:
            proc = None
            if primary_token:
                try:
                    proc = _create_process_as_user(primary_token, command, real_cwd, env, sink)
                except Exception as exc:
                    logger.warning(f"CreateProcessAsUser failed, falling back to subprocess: {exc}")
            if proc is None:
                proc = subprocess.Popen(
                    command, cwd=real_cwd, env=env, stdout=sink, stderr=subprocess.STDOUT
                )
            try:
                exit_code = proc.wait(timeout=timeout)
                duration_ms = int((time.monotonic() - started) * 1000)
            except subprocess.TimeoutExpired:
                proc.kill()
                exit_code = 124
                duration_ms = int((time.monotonic() - started) * 1000)
                text = f"command timed out after {timeout} seconds\n"
                transcript.write_bytes(text.encode("utf-8"))
    except (OSError, ValueError) as exc:
        # Launch failure (B5): exit_code 127, ran=False
        ran, exit_code, duration_ms = False, 127, 0
        error = f"could not run {command[0]!r}: {exc}"
        try:
            transcript.write_bytes(error.encode("utf-8"))
        except Exception:
            pass
    finally:
        if primary_token and primary_token.value:
            kernel32.CloseHandle(primary_token)

    raw_output = transcript.read_bytes() if transcript.is_file() else b""
    stdout_text = raw_output.decode("utf-8", errors="replace")
    transcript_excerpt = "\n".join(stdout_text.splitlines()[-20:])
    output_snippet = stdout_text[:500]

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    now_f = time.time()
    date_compact = ts[:10].replace("-", "")
    receipt_id = f"rcpt_{date_compact}_{int(now_f * 1000)}_{uuid.uuid4().hex[:4]}"

    from . import vcs
    git_head = vcs.head_commit(real_cwd) if vcs.is_repo(real_cwd) else ""

    receipt = {
        "receipt_id": receipt_id,
        "task_id": task_id,
        "workspace": workspace,
        "session_id": session_id or "",
        "command": " ".join(shlex.quote(c) for c in command),
        "argv": command,
        "exit_code": int(exit_code),
        "stdout": stdout_text,
        "stderr": "",
        "stdout_hash": hashlib.sha256(raw_output).hexdigest(),
        "stderr_hash": hashlib.sha256(b"").hexdigest(),
        "transcript_path": str(transcript),
        "transcript_sha256": hashlib.sha256(raw_output).hexdigest(),
        "transcript_excerpt": transcript_excerpt,
        "output_snippet": output_snippet,
        "duration_ms": int(duration_ms),
        "timestamp": ts,
        "recorded_at": now_f,
        "cwd": real_cwd,
        "git_head": git_head,
        "requested_by": caller_id,
        "witnessed_by": "brain-witness",
        "ran": bool(ran),
        "error": error or "",
        "verified": bool(int(exit_code) == 0 and ran),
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
    # B4: Seal failure = fail closed: no receipt returned when DACL seal fails
    try:
        seal_dacl(transcript, 0o644)
        seal_dacl(out_file, 0o644)
    except Exception as exc:
        logger.error(f"Could not apply DACL seal: {exc}")
        if out_file.is_file():
            try:
                out_file.unlink()
            except Exception:
                pass
        _write_pipe_response(h_pipe, {"status": "error", "error": f"DACL seal failed: {exc}"}, kernel32)
        return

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


def _handle_attest_decision(h_pipe, req: dict, vault: Path, logger: logging.Logger, kernel32):
    """Sign the AUTHORIZED decision re-read from the vault, never a caller dict."""
    workspace = req.get("workspace", "")
    task_id = req.get("task_id", "")
    decision_id = req.get("decision_id", "")
    if not (_safe_token(workspace) and _safe_token(task_id) and _safe_token(decision_id)):
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": "invalid workspace/task/decision token"},
                             kernel32)
        return
    path = vault / "workspaces" / workspace / "deliberation" / task_id / "decision.json"
    try:
        decision = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": f"cannot read decision: {exc}"}, kernel32)
        return
    if (str(decision.get("decision_id") or "") != decision_id
            or str(decision.get("task_id") or "") != task_id
            or decision.get("status") != "AUTHORIZED"):
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": "decision is not an AUTHORIZED record "
                                               "for this task"}, kernel32)
        return
    try:
        signed = attest.sign(decision)
    except Exception as exc:
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": f"signing failed: {exc}"}, kernel32)
        return
    path.write_text(json.dumps(signed, indent=2, default=str) + "\n", encoding="utf-8")
    try:
        seal_dacl(path, 0o644)
    except Exception:
        pass
    _write_pipe_response(h_pipe, {"status": "ok", "decision": signed}, kernel32)


def _handle_mint_council_mandate(h_pipe, req: dict, vault: Path,
                                 logger: logging.Logger, kernel32):
    """Re-run every mandate gate against on-disk state, then sign."""
    from . import grants, topology

    workspace = req.get("workspace", "")
    decision_id = req.get("decision_id", "")
    seat = req.get("seat", "")
    role = req.get("role", "")
    source = req.get("source", "")
    target = req.get("target", "")
    try:
        ttl_seconds = int(req.get("ttl_seconds") or 0)
    except (TypeError, ValueError):
        ttl_seconds = 0
    if not all(_safe_token(v) for v in (workspace, decision_id, seat, role, source, target)):
        _write_pipe_response(h_pipe, {"status": "error", "error": "invalid token in request"},
                             kernel32)
        return

    if attest.installed():
        pinned, detail = topology.policy_is_pinned(vault, workspace)
        if not pinned:
            _write_pipe_response(h_pipe, {
                "status": "error",
                "error": f"council_grants policy is not operator-pinned: {detail}",
            }, kernel32)
            return

    decision = None
    room = vault / "workspaces" / workspace / "deliberation"
    if room.is_dir():
        for d in sorted(room.iterdir()):
            p = d / "decision.json"
            if not p.is_file():
                continue
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if str(data.get("decision_id") or "") == decision_id:
                decision = data
                break

    policy = None
    topo_path = vault / "workspaces" / workspace / "meta" / "topology.yaml"
    try:
        raw = yaml.safe_load(topo_path.read_text(encoding="utf-8")) if topo_path.exists() else None
        if isinstance(raw, dict):
            policy = raw.get(topology.COUNCIL_GRANTS_KEY)
            if policy is not None:
                topology._validate_council_grants(policy)
    except Exception as exc:
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": f"policy unreadable: {exc}"}, kernel32)
        return

    grants_dir = vault / "grants"
    count = 0
    candidates = list(grants_dir.glob("mandate_*.json")) \
        + list((grants_dir / "used").glob("mandate_*.json"))
    for p in candidates:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (str(rec.get("kind") or "") == grants.MANDATE_KIND
                and str(rec.get("decision_id") or "") == decision_id):
            count += 1

    ok, why = grants.validate_mandate_mint(decision, seat, role, source, target,
                                           ttl_seconds, policy, count)
    if not ok:
        _write_pipe_response(h_pipe, {"status": "error", "error": why}, kernel32)
        return

    nonce = os.urandom(16).hex()
    now = datetime.now(timezone.utc)
    record = {
        "kind": grants.MANDATE_KIND,
        "grant_id": f"mandate_{nonce[:12]}",
        "nonce": nonce,
        "decision_id": decision_id,
        "task_id": str(decision.get("task_id") or ""),
        "seat": seat,
        "role": role,
        "route": {"from": source, "to": target},
        "workspace": workspace,
        "issued": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires": (now + timedelta(seconds=ttl_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "single_use": True,
        "minted_by": "witness",
    }
    try:
        signed = attest.sign(record)
    except Exception as exc:
        _write_pipe_response(h_pipe, {"status": "error",
                                      "error": f"signing failed: {exc}"}, kernel32)
        return
    grants_dir.mkdir(parents=True, exist_ok=True)
    grant_file = grants_dir / f"{record['grant_id']}.json"
    grant_file.write_text(json.dumps(signed, indent=2, default=str) + "\n", encoding="utf-8")
    try:
        seal_dacl(grant_file, 0o644)
    except Exception:
        pass
    _write_pipe_response(h_pipe, {"status": "ok", "mandate": signed}, kernel32)
