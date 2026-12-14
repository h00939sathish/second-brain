#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""brain-witness — the privileged execution witness for the Second Brain.

INSTALLED ROOT-OWNED AT /usr/local/bin/brain-witness AND NEVER IMPORTED FROM THE VAULT.
That is the whole point: an agent owns every file under the vault, so anything this
process imports must live outside it, or "run the witness" becomes local root.

It provides the witness operations an agent cannot authoritatively do for itself:
  1. run an allow-listed test command as the *agent's own* uid and observe the real exit code
  2. hash the transcript it captured itself
  3. sign the result with a key the agent cannot read, into a directory the agent cannot write
  4. consume bypass grants and mint/revoke role-scoped session grants

It is invoked as:  sudo -n brain-witness exec --task ID --session ID --cwd DIR -- argv...
                  sudo -n brain-witness spend-grant GRANT_ID
                  sudo -n brain-witness mint-session-grant --seat S --role R ...
                  sudo -n brain-witness revoke-session-grant session_<16-hex>
                  sudo -n brain-witness pin-topology --workspace SLUG
                  sudo -n brain-witness grant-bypass --reason TEXT --minutes N
Evidence, spending and session-grant lifecycle commands are NOPASSWD. Unprivileged
session-grant minting still requires the witness to prove task ownership and role binding;
only pinning policy or authorising a bypass requires a password.
"""

import base64
import getpass
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

try:
    import yaml as _yaml  # Optional system PyYAML; the witness has a stdlib fallback.
except ImportError:  # pragma: no cover - exercised on minimal trusted installs
    _yaml = None

if os.name == "posix":
    # POSIX-only: the uid database. Behind the guard so nt can import the module at
    # all — this bare import was why every p13 allow-list probe died in exec_module
    # before reaching `permitted()`, and what tests/test_attest.py pins against.
    import pwd

if getattr(sys, "frozen", False):
    # In frozen exe, strip relative/cwd paths from sys.path so we never import
    # agent-writable code from any vault directory.
    sys.path = [p for p in sys.path if p and p != "." and p != os.getcwd()]


def _program_data() -> str:
    """The machine-global ProgramData directory, read through the shell's
    known-folder API and never through the %ProgramData% env var: agents are
    processes that can export variables, and the trust anchor must not move because
    one did. 'C:\\ProgramData' is the documented system default, not an override.
    (Deliberately duplicated from the vault: this file must import nothing from it.)"""
    import ctypes
    import uuid
    buf = ctypes.c_wchar_p()
    try:
        # FOLDERID_ProgramData {62AB5FE9-1D31-4A9F-A45A-A92DCBED443B}
        guid = uuid.UUID("{62AB5FE9-1D31-4A9F-A45A-A92DCBED443B}")
        hr = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.c_char_p(guid.bytes_le), 0, None, ctypes.byref(buf))
        if hr == 0 and buf.value:
            return buf.value
    finally:
        ctypes.windll.ole32.CoTaskMemFree(buf)
    return "C:\\ProgramData"


def trust_dir_for(platform: str = "") -> str:
    """The trust anchor, resolvable at import time on every platform (the hostile
    probes import this file from outside any vault). POSIX keeps /etc/second-brain
    byte for byte; Windows anchors in the machine-global ProgramData."""
    if (platform or os.name) != "nt":
        return "/etc/second-brain"
    return os.path.join(_program_data(), "second-brain")


def fixed_path_for(platform: str = "") -> str:
    """The child gets this PATH and nothing else, and `permitted()` resolves
    allow-listed names against it, so a poisoned $PATH in the caller's environment
    can neither hide nor fake a test runner. POSIX unchanged; Windows resolves
    against the non-user-writable ProgramData install root only."""
    if (platform or os.name) != "nt":
        return "/usr/local/sbin:/usr/local/bin:/usr/bin"
    return os.pathsep.join([os.path.join(_program_data(), "second-brain", "bin")])


TRUST_DIR = trust_dir_for()
_VAULT = ""
KEY_FILE = os.path.join(TRUST_DIR, "attest.key")
FPR_FILE = os.path.join(TRUST_DIR, "attest.fpr")
VAULTS_FILE = os.path.join(TRUST_DIR, "vaults")
ALLOWED_FILE = os.path.join(TRUST_DIR, "allowed-commands")
FIXED_PATH = fixed_path_for()
# Commands that exit 0 without exercising anything. On the allow-list they would be a
# passwordless route to a root-sealed "test passed" for a test that never ran.
NO_EVIDENCE = ("--help", "-h", "--version", "-V", "--collect-only", "--dry-run", "-n")
# The evidence zones. A sealed file only means something if the directory holding it is
# root's too: otherwise the agent unlinks it, or moves a spent grant back into the set
# `grants/` reads as live.
ROOT_OWNED_DIRS = ("receipts", "grants", "used")
MAX_OUTPUT_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT = 600
MAX_TIMEOUT = 3600


def die(msg: str, code: int = 2) -> None:
    sys.stderr.write(f"brain-witness: {msg}\n")
    raise SystemExit(code)


def require_root() -> None:
    """The authority predicate, not a self-reported flag. POSIX: euid 0 as before.
    nt: there is no euid, and elevation would be no boundary here anyway — so the
    answer is whether this process can open the private key at all. The DACL is the
    check; a process the DACL excludes is not the witness identity, whatever it says."""
    if os.name != "posix":
        if not os.path.isfile(KEY_FILE):
            die(f"no trust root installed: the key is not at {KEY_FILE}, so the "
                "witness has nothing to protect and nothing to sign with")
        try:
            fd = os.open(KEY_FILE, os.O_RDWR)
        except OSError as exc:
            die(f"the private key at {KEY_FILE} will not open for this identity "
                f"({exc}); only the DACL-admitted witness identity may run this")
        os.close(fd)
        return
    if os.geteuid() != 0:
        die("must run as root (sudo -n brain-witness ...); the key and the "
            "receipt directory are only reachable from here")


def vault_root(explicit: str = "") -> str:
    """Refuse to write evidence anywhere the operator has not allow-listed.

    `explicit` (and the module default filled in by `main`) exists because sudo resets
    the environment: a `--vault` flag survives where $SECOND_BRAIN_VAULT would not.
    Either way the allow-list decides, so a flag cannot point the witness at a new vault.
    """
    try:
        allowed = [l.strip() for l in open(VAULTS_FILE) if l.strip()
                   and not l.strip().startswith("#")]
    except OSError:
        die(f"no vault allow-list at {VAULTS_FILE}; refusing to write evidence")
    env = (explicit or _VAULT or os.environ.get("SECOND_BRAIN_VAULT", "")).strip()
    if not env:
        die("pass --vault or set SECOND_BRAIN_VAULT: must name an allow-listed vault")
    real = os.path.realpath(env)
    if os.path.normcase(real) not in [os.path.normcase(os.path.realpath(a))
                                      for a in allowed]:
        die(f"{real} is not an allow-listed vault; add it to {VAULTS_FILE} as root")
    return real


def allowed_prefixes() -> list:
    """Each line is a token *prefix*, matched against argv, so `python3` on its own does
    not belong on the list while `python3 -m pytest` does. Without this the witness is
    a signing oracle for `python3 -c "print(1)"` — a real exit code from a fake test."""
    try:
        with open(ALLOWED_FILE) as fh:
            return [[t for t in l.split() if t] for l in fh
                    if l.strip() and not l.strip().startswith("#")]
    except OSError:
        return []


def permitted(argv: list) -> bool:
    """Is this argv on the allow-list, and is it the *same program* the list names?

    Matching a basename would let `/tmp/anything/pytest` through as `pytest`, which turns
    the witness into a signing oracle for whatever the caller wrote there. So the
    executable is resolved the way the child will resolve it — against `FIXED_PATH` below
    — and must land on the same file the allow-list line names.
    """
    if not argv:
        return False
    resolved = _executable(argv[0])
    if not resolved:
        return False
    for prefix in allowed_prefixes():
        if not prefix or len(argv) < len(prefix):
            continue
        if _executable(prefix[0]) != resolved or argv[1:len(prefix)] != prefix[1:]:
            continue
        return True
    return False


def _executable(name: str) -> str:
    """The absolute path a child would actually run, or "" if there is none."""
    found = shutil.which(name, path=FIXED_PATH)
    return os.path.realpath(found) if found else ""


def safe_token(value: str, what: str) -> str:
    """A bare name, and not one that walks out of the vault with `.` or `..`."""
    token = (value or "").strip()
    if not token or any(c in token for c in "/\\\0"):
        die(f"{what} must be a bare name")
    if token.startswith(".") or token in (".", ".."):
        die(f"{what} may not start with a dot: {token!r}")
    return token


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical(data: dict) -> bytes:
    body = {k: v for k, v in data.items() if k != "attestation"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str).encode("utf-8")


_SESSION_GRANT_ID_RE = re.compile(r"^session_[0-9a-f]{16}$")
_TASK_ID_RE = re.compile(r"^t-[0-9]{8}-[0-9a-f]{6}$")
_SESSION_GRANT_MAX_TTL_SECONDS = 28800
_SESSION_GRANT_MAX_LIVE_PER_SEAT = 2
_AGENT_ALIASES = {
    "claude-code": "claude", "qoder-cli": "qoder", "qodercli": "qoder",
    "antigravity": "agy", "antigravity-cli": "agy",
    "antigravity-ide": "agy", "open-code": "opencode",
}
_AGENT_ROLES = {
    "codex": "planner", "opencode": "builder", "claude": "builder",
    "claude-code": "builder", "qoder": "builder", "crush": "builder",
    "antigravity": "reviewer", "agy": "reviewer", "gemini": "reviewer",
    "hermes": "orchestrator", "freebuff": "builder", "operator": "operator",
}
_ROLES = ("orchestrator", "planner", "builder", "reviewer", "tester")
_DEFAULT_SQUAD_ROLES = {
    "orchestrator": "claude", "planner": "codex", "builder": "codex",
    "reviewer": "agy", "tester": "opencode",
}


def _canonical_seat(value: str) -> str:
    raw = str(value or "").strip().lower()
    return _AGENT_ALIASES.get(raw, raw)


def _minimal_yaml_mapping(text: str) -> dict:
    """Read the simple mapping subset used by task frontmatter and squad.yaml."""
    root = {}
    current = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        line = raw.strip()
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if indent == 0:
            if not value:
                root[key] = {}
                current = key
            else:
                root[key] = _minimal_yaml_scalar(value)
                current = None
        elif current and isinstance(root.get(current), dict):
            root[current][key] = _minimal_yaml_scalar(value)
    return root


def _minimal_yaml_scalar(value: str):
    if value in ("null", "~", ""):
        return ""
    if value.lower() == "true":
        return True
    if value.lower() == "false":
        return False
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value.strip("\"'")


def _yaml_mapping(text: str) -> dict:
    try:
        value = _yaml.safe_load(text) if _yaml else _minimal_yaml_mapping(text)
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _frontmatter(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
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
    return _yaml_mapping("\n".join(lines[1:end]))


def _workspace_squad_roles(path: str):
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = _yaml_mapping(fh.read())
    except OSError:
        return {}
    roles = dict(_DEFAULT_SQUAD_ROLES)
    raw_roles = data.get("roles") or {}
    if not isinstance(raw_roles, dict):
        return {}
    aliases = {"lead": "orchestrator", "qa": "tester"}
    for raw_role, agent in raw_roles.items():
        role_name = aliases.get(str(raw_role), str(raw_role))
        if role_name in _ROLES and agent:
            roles[role_name] = _canonical_seat(agent)
    return roles


def _witness_decision_verified(decision: dict) -> bool:
    """Verify a signed decision with the pinned public key, without importing brain."""
    if not isinstance(decision, dict):
        return False
    attestation = decision.get("attestation")
    if not isinstance(attestation, dict) or attestation.get("alg") != "ed25519":
        return False
    try:
        signature = base64.b64decode(str(attestation.get("sig") or ""), validate=True)
    except (ValueError, TypeError):
        return False
    public_key = os.path.join(TRUST_DIR, "attest.pub")
    if not os.path.isfile(public_key) or not signature:
        return False
    openssl = shutil.which("openssl", path=FIXED_PATH)
    if not openssl:
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="brain-witness-decision-") as tmp:
            msg = os.path.join(tmp, "decision.json")
            sig = os.path.join(tmp, "decision.sig")
            with open(msg, "wb") as fh:
                fh.write(canonical(decision))
            with open(sig, "wb") as fh:
                fh.write(signature)
            result = subprocess.run(
                [openssl, "pkeyutl", "-verify", "-pubin", "-inkey", public_key,
                 "-rawin", "-in", msg, "-sigfile", sig],
                capture_output=True, text=True, timeout=10,
                env={"PATH": FIXED_PATH, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"})
            return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _validate_session_grant_mint(seat: str, role: str, workspace: str,
                                 token_hash: str, ttl_seconds: int) -> tuple[bool, str]:
    if not str(seat or "").strip() or not str(workspace or "").strip():
        return False, "seat and workspace are required"
    if role not in _ROLES:
        return False, f"unknown role {role!r}"
    digest = str(token_hash or "")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        return False, "token_hash must be a 64-character lowercase sha256 hex digest"
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
        return False, "ttl_seconds must be a positive integer"
    if ttl_seconds > _SESSION_GRANT_MAX_TTL_SECONDS:
        return False, (f"ttl {ttl_seconds}s exceeds the session grant maximum "
                       f"{_SESSION_GRANT_MAX_TTL_SECONDS}s")
    return True, ""


def _verify_session_grant_proof_standalone(vault_root_str: str, workspace: str,
                                           seat: str, role: str,
                                           task_id: str) -> tuple[bool, str]:
    """Standalone counterpart of the Windows service's on-disk mint proof."""
    workspace = str(workspace or "").strip()
    seat = _canonical_seat(seat)
    role = str(role or "").strip()
    task_id = str(task_id or "").strip()
    if role == "orchestrator":
        return False, "orchestrator session grants require Administrator/root elevation"
    if role not in _ROLES:
        return False, f"unknown role {role!r}"
    if (not workspace or not seat or any(c in workspace + seat for c in "/\\\0")
            or workspace.startswith(".") or seat.startswith(".")
            or not _TASK_ID_RE.fullmatch(task_id)):
        return False, "workspace, canonical seat or task_id is invalid"

    workspace_root = os.path.join(vault_root_str, "workspaces", workspace)
    task_path = os.path.join(workspace_root, "tasks", task_id + ".md")
    if not os.path.isfile(task_path):
        return False, f"task {task_id} does not exist in workspace {workspace}"
    task = _frontmatter(task_path)
    task_status = str(task.get("status") or "")
    assigned = _canonical_seat(task.get("agent")) == seat
    sessions_dir = os.path.join(workspace_root, "sessions")
    if not assigned and os.path.isdir(sessions_dir):
        for name in os.listdir(sessions_dir):
            if not name.endswith(".md"):
                continue
            session = _frontmatter(os.path.join(sessions_dir, name))
            if (str(session.get("status") or "") == "active"
                    and str(session.get("task_id") or "") == task_id
                    and _canonical_seat(session.get("agent")) == seat):
                assigned = True
                break
    if not assigned:
        return False, f"seat {seat!r} is not assigned to task {task_id}"

    council_elected = False
    decision_path = os.path.join(workspace_root, "deliberation", task_id, "decision.json")
    try:
        with open(decision_path, "r", encoding="utf-8") as fh:
            decision = json.load(fh)
    except (OSError, json.JSONDecodeError):
        decision = None
    if (isinstance(decision, dict) and decision.get("status") == "AUTHORIZED"
            and str(decision.get("task_id") or "") == task_id
            and _witness_decision_verified(decision)):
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
        squad_path = os.path.join(workspace_root, "meta", "squad.yaml")
        squad_roles = _workspace_squad_roles(squad_path)
        assigned_roles = ([str(name) for name, agent in squad_roles.items()
                           if _canonical_seat(agent) == seat]
                          if isinstance(squad_roles, dict) else [])
        if assigned_roles:
            if role not in assigned_roles:
                return False, f"squad.yaml assigns {seat} to {assigned_roles[0]}, not {role}"
        elif _AGENT_ROLES.get(seat) != role:
            return False, f"role {role!r} is not authorized for seat {seat!r}"

    if role == "reviewer" and not council_elected and task_status != "review":
        return False, f"reviewer grants require task status 'review', got {task_status!r}"

    live = 0
    grants_dir = os.path.join(vault_root_str, "grants")
    if os.path.isdir(grants_dir):
        for name in os.listdir(grants_dir):
            if not name.startswith("session_") or not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(grants_dir, name), "r", encoding="utf-8") as fh:
                    record = json.load(fh)
            except (OSError, json.JSONDecodeError):
                continue
            if (not isinstance(record, dict)
                    or record.get("kind") != "session-grant"
                    or str(record.get("workspace") or "") != workspace
                    or str(record.get("task_id") or "") != task_id
                    or _canonical_seat(record.get("seat")) != seat):
                continue
            try:
                expires = datetime.strptime(str(record.get("expires") or ""),
                                            "%Y-%m-%dT%H:%M:%SZ").replace(
                                                tzinfo=timezone.utc)
                expired = expires <= datetime.now(timezone.utc)
            except ValueError:
                expired = False
            if not expired:
                live += 1
    if live >= _SESSION_GRANT_MAX_LIVE_PER_SEAT:
        return False, (f"{live} live session grants already exist for "
                       f"({workspace}, {task_id}, {seat}); the maximum is "
                       f"{_SESSION_GRANT_MAX_LIVE_PER_SEAT}")
    return True, ""


def sign(data: dict) -> dict:
    if not os.path.isfile(KEY_FILE):
        die(f"attestation key missing at {KEY_FILE}")
    # `sealed_by` goes inside the signed body, not the attestation envelope: everything
    # under "attestation" is excluded from the canonical form, so metadata parked there
    # would be free for an agent to rewrite.
    body = dict(data)
    body.setdefault("sealed_by", {"uid": _uid(), "pid": os.getpid(),
                                  "sealed": now_iso()})
    # POSIX keeps /tmp exactly as before; nt lets tempfile speak for the platform.
    msg_dir = "/tmp" if os.name == "posix" else tempfile.gettempdir()
    msg = os.path.join(msg_dir, ".brain-witness-msg.%d" % os.getpid())
    sig = os.path.join(msg_dir, ".brain-witness-sig.%d" % os.getpid())
    try:
        with open(msg, "wb") as fh:
            fh.write(canonical(body))
        res = subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", KEY_FILE,
                              "-rawin", "-in", msg, "-out", sig],
                             capture_output=True, text=True)
        if res.returncode != 0:
            die(f"signing failed: {res.stderr.strip()}")
        signature = base64.b64encode(open(sig, "rb").read()).decode("ascii")
    finally:
        for path in (msg, sig):
            try:
                os.unlink(path)
            except OSError:
                pass
    out = dict(body)
    out["attestation"] = {
        "alg": "ed25519",
        "key": hashlib.sha256(open(os.path.join(TRUST_DIR, "attest.pub"), "rb").read())
               .hexdigest()[:16],
        "sig": signature,
        "trust_mode": "installed",
    }
    return out


def _uid():
    """The kernel uid, where the concept exists. On nt identity is expressed by the
    DACL on the key, not by a number, so there is simply nothing to report."""
    return os.getuid() if hasattr(os, "getuid") else None


def _seal_nt(path: str, mode: int) -> None:
    """Apply real Windows DACL seal (W2 spec sec 1)."""
    import ctypes
    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32
    is_dir = os.path.isdir(path)
    if is_dir:
        sddl = ("D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FRFX;;;BU)"
                if (mode & 0o044) else "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)")
    else:
        sddl = ("D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;BU)"
                if (mode & 0o044) else "D:P(A;;FA;;;SY)(A;;FA;;;BA)")
    pSD = ctypes.c_void_p()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(pSD), None):
        die(f"could not build security descriptor for {path}: winerror {kernel32.GetLastError()}")
    try:
        dacl = ctypes.c_void_p()
        pbPresent, pbDefaulted = ctypes.c_int(), ctypes.c_int()
        advapi32.GetSecurityDescriptorDacl(pSD, ctypes.byref(pbPresent), ctypes.byref(dacl), ctypes.byref(pbDefaulted))
        res = advapi32.SetNamedSecurityInfoW(str(path), 1, 4 | 0x80000000, None, None, dacl, None)
        if res != 0:
            die(f"could not seal {path}: SetNamedSecurityInfoW failed with status {res}")
    finally:
        kernel32.LocalFree(pSD)


def _seal(path: str, mode: int) -> None:
    """Unwritable-by-anyone-but-root: chmod + chown root on POSIX; real DACL on nt."""
    if os.name == "posix":
        os.chmod(path, mode)
        os.chown(path, 0, 0)
        return
    if os.name == "nt":
        _seal_nt(path, mode)
        return
    die(f"cannot seal {path} on unsupported platform {os.name}")


def write_private(path: str, text: str, mode: int = 0o644) -> None:
    """Root-owned, agent-readable, agent-unwritable. Directory ownership is what stops
    an agent unlinking or replacing a receipt.

    Only the directories the witness owns outright get sealed. `meta/` holds the
    topology an agent is still allowed to *propose* — the pin is what it cannot approve —
    so taking that directory away would stop the protocol, not the attack.
    """
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    if os.path.basename(parent) in ROOT_OWNED_DIRS:
        if os.name == "posix":
            stat = os.stat(parent)
            if stat.st_uid != 0 or stat.st_mode & 0o022:
                _seal(parent, 0o755)
        elif os.name == "nt":
            _seal(parent, 0o755)
    tmp = path + ".witness.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    _seal(tmp, mode)
    os.replace(tmp, path)


def parse_flags(argv: list) -> tuple:
    flags, rest = {}, []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            rest = argv[i + 1:]
            break
        if tok.startswith("--"):
            flags[tok[2:]] = argv[i + 1] if i + 1 < len(argv) else ""
            i += 2
            continue
        rest.append(tok)
        i += 1
    return flags, rest


def cmd_exec(argv: list) -> int:
    flags, command = parse_flags(argv)
    if not command:
        die("exec needs a command after --")
    # `python3 -m unittest --help` exits 0 having proved nothing. A receipt is only worth
    # signing for a run that could have failed.
    if any(tok in NO_EVIDENCE for tok in command[1:]):
        die("a help or version flag is not evidence: it exits 0 without running anything")
    task_id = safe_token(flags.get("task"), "--task")
    workspace = safe_token(flags.get("workspace") or "global", "--workspace")

    if not permitted(command):
        die(f"{command[:3]!r} is not an allow-listed command in {ALLOWED_FILE}; the "
            f"witness signs real test runs, not arbitrary programs")

    root = vault_root()
    cwd = os.path.realpath(flags.get("cwd") or root)
    # normcase is identity on POSIX and silences case differences on nt.
    if (not os.path.normcase(cwd).startswith(os.path.normcase(root + os.sep))
            and os.path.normcase(cwd) != os.path.normcase(root)):
        die("--cwd must live inside the allow-listed vault")
    if not os.path.isdir(cwd):
        die(f"--cwd {cwd} is not a directory")

    try:
        timeout = min(int(flags.get("timeout") or DEFAULT_TIMEOUT), MAX_TIMEOUT)
    except ValueError:
        die("--timeout must be an integer")

    if os.name == "posix":
        drop_uid = int(os.environ.get("SUDO_UID", "0"))
        drop_gid = int(os.environ.get("SUDO_GID", "0"))
        if drop_uid <= 0:
            die("cannot determine the calling uid to drop privileges to")
    else:
        drop_uid = 0
        drop_gid = 0

    log_dir = os.path.join(vault_root(), "workspaces", workspace, "logs")
    os.makedirs(log_dir, exist_ok=True)
    # The name is unguessable and created O_EXCL|O_NOFOLLOW: a predictable transcript
    # name is a file the caller can pre-plant, and as root that is an arbitrary write.
    # The directory itself stays the vault's — `logs/` also holds daemon state.
    transcript = os.path.join(log_dir,
                              f"witness-{task_id}-{int(time.time())}-{os.urandom(4).hex()}.log")
    started = time.monotonic()
    if os.name == "posix":
        env = {
            "PATH": FIXED_PATH,
            "HOME": pwd.getpwuid(drop_uid).pw_dir,
            "USER": pwd.getpwuid(drop_uid).pw_name,
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "BRAIN_WITNESSED": "1",
        }
        drop = {"preexec_fn": lambda: (os.setgid(drop_gid), os.setuid(drop_uid)),
                "start_new_session": True}
    else:
        # No POSIX uid db here: HOME/USER from what the process is actually running as.
        env = {
            "PATH": FIXED_PATH,
            "HOME": os.environ.get("USERPROFILE", ""),
            "USER": getpass.getuser(),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "BRAIN_WITNESSED": "1",
        }
        drop = {}  # privilege dropping is a setuid concept; the W2 service runs pre-scoped
    try:
        # O_NOFOLLOW is POSIX-only hardening (symlinked transcript = arbitrary write);
        # absent on nt, where the flag does not exist to request.
        nofollow = os.O_NOFOLLOW if hasattr(os, "O_NOFOLLOW") else 0
        sink_fd = os.open(transcript, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow,
                          0o600)
        with open(sink_fd, "wb") as sink:
            proc = subprocess.Popen(
                command, cwd=cwd, env=env, stdout=sink, stderr=subprocess.STDOUT,
                **drop,
            )
            try:
                exit_code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                exit_code = 124
    except OSError as exc:
        die(f"could not run {command[0]!r}: {exc}")

    raw = open(transcript, "rb").read(MAX_OUTPUT_BYTES + 1)
    if len(raw) > MAX_OUTPUT_BYTES:
        die(f"command produced more than {MAX_OUTPUT_BYTES} bytes of output; "
            f"refusing to record a truncated transcript")
    text = raw.decode("utf-8", errors="replace")
    caller = pwd.getpwuid(drop_uid).pw_name if os.name == "posix" else getpass.getuser()

    receipt = {
        "receipt_id": f"rcpt_{time.strftime('%Y%m%d')}_{int(time.time() * 1000)}_w",
        "task_id": task_id,
        "workspace": workspace,
        "session_id": flags.get("session", ""),
        "command": " ".join(shlex.quote(c) for c in command),
        "argv": command,
        "exit_code": int(exit_code),
        "stdout": text,
        "stderr": "",
        "stdout_hash": hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest(),
        "stderr_hash": hashlib.sha256(b"").hexdigest(),
        "transcript_path": transcript,
        "transcript_sha256": hashlib.sha256(raw).hexdigest(),
        "duration_ms": int((time.monotonic() - started) * 1000),
        "timestamp": now_iso(),
        "recorded_at": time.time(),
        "cwd": cwd,
        "requested_by": caller,
        "witnessed_by": "brain-witness",
        "verified": int(exit_code) == 0,
    }
    signed = sign(receipt)
    out = os.path.join(vault_root(), "workspaces", workspace, "receipts",
                       f"{receipt['receipt_id']}.json")
    _seal(transcript, 0o644)
    write_private(out, json.dumps(signed, indent=2, default=str) + "\n")
    print(json.dumps(signed, indent=2, default=str))
    return 0 if exit_code == 0 else 1


def cmd_pin_topology(argv: list) -> int:
    """Sign the hash of a workspace topology. Requires a password, so an agent cannot
    rewrite its own routing policy and then legitimise the rewrite."""
    flags, _ = parse_flags(argv)
    workspace = safe_token(flags.get("workspace"), "--workspace")
    path = os.path.join(vault_root(), "workspaces", workspace, "meta", "topology.yaml")
    if not os.path.isfile(path):
        die(f"no topology at {path}")
    digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
    record = sign({
        "kind": "topology-pin",
        "workspace": workspace,
        "sha256": digest,
        "timestamp": now_iso(),
        "pinned_by_uid": int(os.environ.get("SUDO_UID", "0")),
        "note": flags.get("note", ""),
    })
    write_private(os.path.join(vault_root(), "workspaces", workspace, "meta",
                               "topology.pin.json"),
                  json.dumps(record, indent=2, default=str) + "\n")
    print(f"pinned {workspace} topology at sha256={digest[:16]}…")
    return 0


def cmd_grant_bypass(argv: list) -> int:
    """Mint a single-use, time-boxed bypass grant. Password-gated by design: this is
    the human authorising an agent to step outside the boundary, so it cannot be minted
    from inside that boundary."""
    flags, _ = parse_flags(argv)
    reason = (flags.get("reason") or "").strip()
    seat = safe_token(flags.get("seat"), "--seat")
    if len(reason) < 10:
        die("--reason is required and must explain the emergency (>= 10 chars)")
    if not seat:
        die("--seat is required: name the one seat this grant applies to")
    try:
        minutes = min(int(flags.get("minutes") or 30), 240)
    except ValueError:
        die("--minutes must be an integer")
    nonce = os.urandom(16).hex()
    grant = {
        "kind": "bypass-grant",
        "grant_id": f"grant_{nonce[:12]}",
        "nonce": nonce,
        "seat": seat,
        "reason": reason,
        "issued": now_iso(),
        "expires": (datetime.now(timezone.utc) + timedelta(minutes=minutes))
                   .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "authorised_by_uid": int(os.environ.get("SUDO_UID", "0")),
        "single_use": True,
    }
    signed = sign(grant)
    # 0644, not 0600: the seat has to read its own grant to present it. Root ownership
    # is what makes it unforgeable and unwritable; the secret was never the file, it is
    # the key that signed it.
    write_private(os.path.join(vault_root(), "grants", f"{grant['grant_id']}.json"),
                  json.dumps(signed, indent=2, default=str) + "\n")
    sys.stderr.write(f"grant {grant['grant_id']} valid for {minutes}m for seat {seat}\n")
    print(signed["attestation"]["sig"] + "." + nonce)
    return 0


def cmd_spend_grant(argv: list) -> int:
    """Move a grant out of the live set. NOPASSWD by design, and one-directional: an
    agent may close a door that was opened for it, but only a password opens a new one.

    Without this, `grants/` being root-owned — which is the point of it — would leave the
    holder unable to consume its own grant, and every gate would see a live record
    forever.
    """
    flags, rest = parse_flags(argv)
    grant_id = safe_token(rest[0] if rest else flags.get("grant"), "grant id")
    directory = os.path.join(vault_root(), "grants")
    path = os.path.join(directory, f"{grant_id}.json")
    if not os.path.isfile(path):
        die(f"no grant {grant_id} on record (already spent?)")
    used = os.path.join(directory, "used")
    os.makedirs(used, exist_ok=True)
    _seal(used, 0o700)
    os.replace(path, os.path.join(used, f"{grant_id}.json"))
    # A spent record still carries a live-looking signature; only an unspent grant needs
    # to be readable by the seat it was minted for.
    _seal(os.path.join(used, f"{grant_id}.json"), 0o600)
    sys.stderr.write(f"grant {grant_id} spent\n")
    return 0


def cmd_mint_session_grant(argv: list) -> int:
    """Mint an immutable role/workspace/task grant from a one-way token hash."""
    flags, _ = parse_flags(argv)
    seat = _canonical_seat(flags.get("seat", ""))
    role = (flags.get("role") or "").strip()
    workspace = (flags.get("workspace") or "").strip()
    task_id = (flags.get("task-id") or "").strip()
    token_hash = (flags.get("token-hash") or "").strip()
    try:
        ttl_seconds = int(flags.get("ttl-seconds") or 0)
    except (TypeError, ValueError):
        die("--ttl-seconds must be an integer")
    if not safe_token(workspace, "--workspace") or not safe_token(seat, "--seat"):
        die("--seat and --workspace must be bare names")
    if not _TASK_ID_RE.fullmatch(task_id):
        die("--task-id must be a valid task id")
    ok, why = _validate_session_grant_mint(seat, role, workspace,
                                           token_hash, ttl_seconds)
    if not ok:
        die(why)

    caller_uid = os.environ.get("SUDO_UID", "")
    if caller_uid and caller_uid != "0":
        ok, why = _verify_session_grant_proof_standalone(
            vault_root(), workspace, seat, role, task_id)
        if not ok:
            die(why)

    try:
        pid = int(flags.get("pid") or 0)
    except (TypeError, ValueError):
        die("--pid must be an integer")
    issued = datetime.now(timezone.utc)
    grant_id = f"session_{os.urandom(8).hex()}"
    record = {
        "kind": "session-grant",
        "grant_id": grant_id,
        "token_hash": token_hash,
        "seat": seat,
        "role": role,
        "workspace": workspace,
        "task_id": task_id,
        "pid": pid,
        "session_id": (flags.get("session-id") or "").strip(),
        "issued": issued.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires": (issued + timedelta(seconds=ttl_seconds)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"),
        "minted_by": "witness",
    }
    signed = sign(record)
    if not _SESSION_GRANT_ID_RE.fullmatch(str(signed.get("grant_id") or "")):
        die("signed session grant has an invalid grant id")
    path = os.path.join(vault_root(), "grants", f"{grant_id}.json")
    write_private(path, json.dumps(signed, indent=2, default=str) + "\n")
    print(json.dumps({"status": "ok", "grant": signed}, indent=2, default=str))
    return 0


def cmd_revoke_session_grant(argv: list) -> int:
    """Move only a session grant to the sealed used directory; repeated calls succeed."""
    flags, rest = parse_flags(argv)
    grant_id = (rest[0] if rest else flags.get("grant-id") or "").strip()
    if not _SESSION_GRANT_ID_RE.fullmatch(grant_id):
        die("grant id must be a session_<16-hex> id")
    grants_dir = os.path.join(vault_root(), "grants")
    live = os.path.join(grants_dir, f"{grant_id}.json")
    used_dir = os.path.join(grants_dir, "used")
    used = os.path.join(used_dir, f"{grant_id}.json")
    if not os.path.isfile(live):
        print(json.dumps({"status": "ok", "result": {
            "grant_id": grant_id, "already_revoked": True}}, indent=2))
        return 0
    os.makedirs(used_dir, exist_ok=True)
    _seal(used_dir, 0o700)
    os.replace(live, used)
    _seal(used, 0o600)
    print(json.dumps({"status": "ok", "result": {
        "grant_id": grant_id, "already_revoked": False}}, indent=2))
    return 0


def can_sign_directly() -> bool:
    """True if this process can open the private key read-write (the DACL check)."""
    if os.name == "posix":
        return os.geteuid() == 0
    if not os.path.isfile(KEY_FILE):
        return False
    try:
        fd = os.open(KEY_FILE, os.O_RDWR)
        os.close(fd)
        return True
    except OSError:
        return False


def client_dispatch(command: str, argv: list) -> int:
    """Forward witness request to the Windows named pipe service."""
    flags, rest = parse_flags(argv)
    pipe_name = r"\\.\pipe\brain-witness"
    if command == "exec":
        req = {
            "action": "exec",
            "task": flags.get("task", ""),
            "workspace": flags.get("workspace", ""),
            "session": flags.get("session", ""),
            "cwd": flags.get("cwd", ""),
            "timeout": flags.get("timeout", ""),
            "vault": _VAULT,
            "argv": rest,
        }
    elif command == "pin-topology":
        req = {
            "action": "pin-topology",
            "workspace": flags.get("workspace", ""),
            "note": flags.get("note", ""),
            "vault": _VAULT,
        }
    elif command == "grant-bypass":
        req = {
            "action": "grant-bypass",
            "seat": flags.get("seat", ""),
            "reason": flags.get("reason", ""),
            "minutes": flags.get("minutes", ""),
            "vault": _VAULT,
        }
    elif command == "mint-session-grant":
        req = {
            "action": "mint-session-grant",
            "seat": flags.get("seat", ""),
            "role": flags.get("role", ""),
            "workspace": flags.get("workspace", ""),
            "task_id": flags.get("task-id", ""),
            "token_hash": flags.get("token-hash", ""),
            "ttl_seconds": flags.get("ttl-seconds", ""),
            "pid": flags.get("pid", ""),
            "session_id": flags.get("session-id", ""),
            "vault": _VAULT,
        }
    elif command == "revoke-session-grant":
        req = {
            "action": "revoke-session-grant",
            "grant_id": rest[0] if rest else flags.get("grant-id", ""),
            "vault": _VAULT,
        }
    elif command == "status":
        req = {"action": "ping"}
    else:
        die(f"cannot run {command!r} as unprivileged client")

    try:
        with open(pipe_name, "r+b", buffering=0) as f:
            f.write(json.dumps(req, default=str).encode("utf-8") + b"\n")
            line = f.readline().decode("utf-8", errors="replace").strip()
            if not line:
                die("witness service returned empty response")
            resp = json.loads(line)
    except Exception as exc:
        die(f"witness service unreachable at {pipe_name}: {exc}")

    if resp.get("status") != "ok":
        die(f"witness refused: {resp.get('error', 'unknown error')}")

    if command == "exec":
        rcpt = resp["receipt"]
        print(json.dumps(rcpt, indent=2, default=str))
        return 0 if rcpt.get("exit_code") == 0 else 1
    elif command == "pin-topology":
        print(f"pinned {flags.get('workspace')} topology at sha256={resp.get('digest', '')[:16]}…")
        return 0
    elif command == "grant-bypass":
        print(resp.get("token", ""))
        return 0
    elif command == "mint-session-grant":
        print(json.dumps({"status": "ok", "grant": resp.get("grant", {})},
                         indent=2, default=str))
        return 0
    elif command == "revoke-session-grant":
        print(json.dumps({"status": "ok", "result": resp.get("result", {})},
                         indent=2, default=str))
        return 0
    elif command == "status":
        print(json.dumps({"service": "running", "pipe": pipe_name}, indent=2))
        return 0
    return 0


def cmd_service(argv: list) -> int:
    """Run the Windows witness named-pipe service daemon."""
    if os.name != "nt":
        die("witness service is only supported on Windows (os.name == 'nt')")
    flags, rest = parse_flags(argv)
    sub = rest[0] if rest else (argv[0] if argv else "run")
    if sub in ("check", "probe"):
        try:
            from brain import service as svc_mod  # noqa: F401
            print("witness service module loaded successfully")
            return 0
        except ImportError as exc:
            die(f"brain.service not available: {exc}")
    if sub == "run":
        require_root()
        try:
            from brain import service as svc_mod
            svc_mod.run_pipe_server(vault_dir=vault_root())
            return 0
        except ImportError as exc:
            die(f"brain.service not available to run service: {exc}")
    die(f"unknown service subcommand {sub!r}")


def main(argv: list) -> int:
    global _VAULT
    if len(argv) < 2:
        die("usage: brain-witness {exec|spend-grant|mint-session-grant|revoke-session-grant|"
            "pin-topology|grant-bypass|service|status} [...]")
    _VAULT = (parse_flags(argv[2:])[0].get("vault") or "").strip()
    command = argv[1]

    if command == "service":
        return cmd_service(argv[2:])

    if os.name == "nt" and not can_sign_directly():
        return client_dispatch(command, argv[2:])

    require_root()
    if command == "exec":
        return cmd_exec(argv[2:])
    if command == "spend-grant":
        return cmd_spend_grant(argv[2:])
    if command == "pin-topology":
        return cmd_pin_topology(argv[2:])
    if command == "grant-bypass":
        return cmd_grant_bypass(argv[2:])
    if command == "mint-session-grant":
        return cmd_mint_session_grant(argv[2:])
    if command == "revoke-session-grant":
        return cmd_revoke_session_grant(argv[2:])
    if command == "status":
        print(json.dumps({"key": os.path.isfile(KEY_FILE),
                          "vaults": open(VAULTS_FILE).read().split()
                          if os.path.isfile(VAULTS_FILE) else [],
                          "allowed": [" ".join(p) for p in allowed_prefixes()]}, indent=2))
        return 0
    die(f"unknown subcommand {command!r}")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
