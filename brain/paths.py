# -*- coding: utf-8 -*-
"""Vault resolution, atomic writes and a cross-platform advisory lock."""

import ctypes
import json
import os
import socket
import stat
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import const

# ---- vault ---------------------------------------------------------------

USER_CONFIG = Path.home() / ".config" / "second-brain" / "vault"


def vault_path() -> Path:
    """Resolve the vault.

    Order: $SECOND_BRAIN_VAULT -> ~/.config/second-brain/vault -> the directory
    containing this package. Never raises; returns a Path even if it is missing
    so callers can produce their own error message.
    """
    env = os.environ.get("SECOND_BRAIN_VAULT")
    if env:
        return Path(env).expanduser().resolve()
    try:
        if USER_CONFIG.exists():
            raw = USER_CONFIG.read_text(encoding="utf-8").strip()
            if raw:
                return Path(raw).expanduser().resolve()
    except OSError:
        pass
    return Path(__file__).resolve().parent.parent


def __getattr__(name: str):
    """`paths.VAULT` stays readable but always resolves the current vault."""
    if name == "VAULT":
        return vault_path()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


META_DIR = const.META_DIR
WORKSPACES_DIR = const.WORKSPACES_DIR
L0_NAME = const.L0_NAME
DB_NAME = const.DB_NAME


def meta_path() -> Path:
    return vault_path() / META_DIR


def config_path() -> Path:
    return meta_path() / const.CONFIG_NAME


def workspaces_path() -> Path:
    return meta_path() / const.WORKSPACES_NAME


def l0_path() -> Path:
    return meta_path() / const.L0_NAME


def db_path() -> Path:
    return meta_path() / const.DB_NAME


def heartbeat_path() -> Path:
    return meta_path() / const.HEARTBEAT_NAME


def workspaces_root() -> Path:
    return vault_path() / WORKSPACES_DIR


def logs_dir(workspace: str = "") -> Path:
    """Dispatch logs live per workspace so two projects never share a log file."""
    from . import workspaces as ws_mod  # local import avoids an import cycle
    ws = workspace or ws_mod.default_workspace()
    return workspaces_root() / ws / "logs"


def is_initialised() -> bool:
    return meta_path().is_dir()


# ---- time ----------------------------------------------------------------


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(ts_str):
    """Parse an ISO second-precision timestamp. Returns None when unusable."""
    if not ts_str:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ"):
        try:
            return datetime.strptime(str(ts_str).strip(), fmt).replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            continue
    return None


def time_ago(ts_str) -> str:
    ts = parse_ts(ts_str)
    if ts is None:
        return "?"
    seconds = (datetime.now(timezone.utc) - ts).total_seconds()
    if seconds < 0:
        return "just now"
    if seconds >= 86400:
        return f"{int(seconds // 86400)}d ago"
    if seconds >= 3600:
        return f"{int(seconds // 3600)}h ago"
    return f"{int(seconds // 60)}m ago"


def stamp(minutes: int = 0, days: int = 0) -> str:
    dt = datetime.now(timezone.utc) + timedelta(minutes=minutes, days=days)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- writing -------------------------------------------------------------


def atomic_write(path: Path, content: str) -> None:
    """Write via tmp + rename so a reader never sees a half-written record."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def read_text(path: Path) -> str:
    """Read with universal newlines so CRLF records written on Windows still parse."""
    return path.read_text(encoding="utf-8", errors="replace")


def write_json(path: Path, data) -> None:
    atomic_write(path, json.dumps(data, indent=2, sort_keys=False) + "\n")


def read_json(path: Path, default=None):
    try:
        return json.loads(read_text(path))
    except (OSError, ValueError):
        return default


# ---- sealing ---------------------------------------------------------------
#
# nt structures for the seal below. Defined unconditionally because ctypes
# structures are inert on posix — only the WinDLL binds are Windows-only.

SE_FILE_OBJECT = 1
TOKEN_QUERY = 0x0008
TokenUser = 1
ERROR_SUCCESS = 0
DACL_SECURITY_INFORMATION = 0x00000004
PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
FILE_ALL_ACCESS = 0x001F01FF
GRANT_ACCESS = 1
TRUSTEE_IS_SID = 0
TRUSTEE_IS_USER = 1
INHERITED_ACE = 0x10


class TRUSTEE_W(ctypes.Structure):
    """The win32 trustee; `Trustee` overlays the name/sid union, and the seal
    only ever uses the SID form."""
    _fields_ = [
        ("pMultipleTrustee", ctypes.c_void_p),
        ("MultipleTrusteeOperation", ctypes.c_int),
        ("TrusteeForm", ctypes.c_int),
        ("TrusteeType", ctypes.c_int),
        ("Trustee", ctypes.c_void_p),
    ]


class EXPLICIT_ACCESS_W(ctypes.Structure):
    _fields_ = [
        ("grfAccessPermissions", ctypes.c_ulong),
        ("grfAccessMode", ctypes.c_int),
        ("grfInheritance", ctypes.c_ulong),
        ("Trustee", TRUSTEE_W),
    ]


class ACL(ctypes.Structure):
    _fields_ = [
        ("AclRevision", ctypes.c_ubyte),
        ("Sbz1", ctypes.c_ubyte),
        ("AclSize", ctypes.c_ushort),
        ("AceCount", ctypes.c_ushort),
        ("Sbz2", ctypes.c_ushort),
    ]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", ctypes.c_ulong)]


class TOKEN_USER(ctypes.Structure):
    _fields_ = [("User", SID_AND_ATTRIBUTES)]


_WINAPI_RELAY = None


def _winapi():
    """Bind the advapi32/kernel32 calls the seal needs, once, and only for the
    Platforms that call them."""
    global _WINAPI_RELAY
    if _WINAPI_RELAY is not None:
        return _WINAPI_RELAY
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.OpenProcessToken.argtypes = (ctypes.c_void_p, ctypes.c_ulong,
                                          ctypes.POINTER(ctypes.c_void_p))
    advapi32.OpenProcessToken.restype = ctypes.c_int
    advapi32.GetTokenInformation.argtypes = (ctypes.c_void_p, ctypes.c_ulong,
                                             ctypes.c_void_p, ctypes.c_ulong,
                                             ctypes.POINTER(ctypes.c_ulong))
    advapi32.GetTokenInformation.restype = ctypes.c_int
    advapi32.GetLengthSid.argtypes = (ctypes.c_void_p,)
    advapi32.GetLengthSid.restype = ctypes.c_ulong
    advapi32.GetAce.argtypes = (ctypes.c_void_p, ctypes.c_ulong,
                                ctypes.POINTER(ctypes.c_void_p))
    advapi32.GetAce.restype = ctypes.c_int
    advapi32.GetNamedSecurityInfoW.argtypes = (
        ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p))
    advapi32.GetNamedSecurityInfoW.restype = ctypes.c_ulong
    advapi32.SetNamedSecurityInfoW.argtypes = (
        ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
    advapi32.SetNamedSecurityInfoW.restype = ctypes.c_ulong
    advapi32.SetEntriesInAclW.argtypes = (
        ctypes.c_ulong, ctypes.POINTER(EXPLICIT_ACCESS_W), ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p))
    advapi32.SetEntriesInAclW.restype = ctypes.c_ulong
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel32.LocalFree.restype = ctypes.c_void_p
    _WINAPI_RELAY = (kernel32, advapi32)
    return _WINAPI_RELAY


def seal_private(path: Path) -> None:
    """Seal an engine-written secret so only its owner can read or change it.

    posix: chmod 0o600 — authoritative there, so the mode is verified after the
    call. nt: os.chmod is a read-only-attribute no-op and would leave the file
    inheriting the vault's DACL (Users read, Authenticated Users and the
    sandbox groups modify), so an explicit DACL is applied instead: exactly the
    current user's SID gets full access and inheritance is removed. SYSTEM and
    Administrators are dropped deliberately — 0o600 would not let a *different*
    elevated account read the file either. Idempotent, and fails closed: the
    written DACL is verified through the same read path the tests use, and
    failure raises rather than leaving a file pretending to be protected.
    """
    path = Path(path)
    if os.name == "nt":
        _seal_windows(path)
        return
    os.chmod(path, 0o600)
    ok, why = is_owner_private(path)
    if not ok:
        raise OSError(f"could not seal {path}: {why}")


def is_owner_private(path: Path) -> tuple:
    """(ok, reason): does the file carry the platform's real owner-only seal?

    The single contract `seal_private` verifies with and every test asserts
    through, so the two can never drift. On posix that is mode 0o600; on nt it
    is an explicit DACL with exactly one ACE — the current user's SID, full
    access, not inherited.
    """
    path = Path(path)
    if os.name != "nt":
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError as exc:
            return False, str(exc)
        if mode != 0o600:
            return False, f"mode is {oct(mode)}, expected 0o600"
        return True, ""
    try:
        entries = dacl_entries(path)
    except OSError as exc:
        return False, f"cannot read the DACL: {exc}"
    try:
        sid = _current_user_sid()
    except OSError as exc:
        return False, f"cannot identify the current user: {exc}"
    if len(entries) != 1:
        return False, (
            f"expected exactly one ACE (current user, full access, explicit), "
            f"found {[e for e in entries]}")
    ace_sid, mask, inherited = entries[0]
    if ace_sid != sid:
        return False, "the DACL grants someone other than the current user"
    if inherited:
        return False, "the DACL ACE is inherited, so the parent's grants return"
    if mask & FILE_ALL_ACCESS != FILE_ALL_ACCESS:
        return False, f"access mask {hex(mask)} is not full access"
    return True, ""


def dacl_entries(path: Path) -> list:
    """[nt] The file's DACL, read through the same security API the seal writes
    with: [(sid_bytes, access_mask, inherited), ...]. A test verifies the seal
    against what was actually deployed, never against icacls's localised
    printed output or a subprocess that could itself be tampered with."""
    if os.name != "nt":
        raise NotImplementedError("dacl_entries is a Windows call")
    kernel32, advapi32 = _winapi()
    dacl, sd = ctypes.c_void_p(), ctypes.c_void_p()
    res = advapi32.GetNamedSecurityInfoW(
        str(path), SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
        None, None, ctypes.byref(dacl), None, ctypes.byref(sd))
    if res != ERROR_SUCCESS:
        raise OSError(f"GetNamedSecurityInfoW failed on {path} "
                      f"(status {res}, winerror {ctypes.get_last_error()})")
    try:
        entries = []
        acl = ACL.from_address(dacl.value)
        for i in range(acl.AceCount):
            ace = ctypes.c_void_p()
            advapi32.GetAce(dacl, i, ctypes.byref(ace))
            header = ctypes.string_at(ace.value, 8)  # type, flags, size, mask
            flags = header[1]
            mask = int.from_bytes(header[4:8], "little")
            sid_ptr = ctypes.c_void_p(ace.value + 8)
            sid_len = advapi32.GetLengthSid(sid_ptr)
            entries.append((ctypes.string_at(sid_ptr.value, sid_len),
                            mask, bool(flags & INHERITED_ACE)))
        return entries
    finally:
        kernel32.LocalFree(sd)


def _current_user_sid() -> bytes:
    """[nt] The calling account's SID from the process token — no account-name
    lookup, no icacls/whoami shell-out an agent could steer."""
    if os.name != "nt":
        raise NotImplementedError("_current_user_sid is a Windows call")
    kernel32, advapi32 = _winapi()
    token = ctypes.c_void_p()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY,
                                     ctypes.byref(token)):
        raise OSError(f"OpenProcessToken failed "
                      f"(winerror {ctypes.get_last_error()})")
    try:
        length = ctypes.c_ulong()
        advapi32.GetTokenInformation(token, TokenUser, None, 0, ctypes.byref(length))
        buf = ctypes.create_string_buffer(length.value)
        if not advapi32.GetTokenInformation(token, TokenUser, buf, length.value,
                                            ctypes.byref(length)):
            raise OSError(f"GetTokenInformation failed "
                          f"(winerror {ctypes.get_last_error()})")
        user = TOKEN_USER.from_buffer(buf)
        return ctypes.string_at(user.User.Sid, advapi32.GetLengthSid(user.User.Sid))
    finally:
        kernel32.CloseHandle(token)


def _seal_windows(path: Path) -> None:
    """The nt branch of seal_private: an explicit owner-only DACL through
    SetNamedSecurityInfoW. icacls.exe was considered and rejected — deciding
    correctness would then mean parsing its localised printed output, while
    the security API can be read back exactly as it was written."""
    kernel32, advapi32 = _winapi()
    sid = _current_user_sid()
    sid_addr = ctypes.cast(ctypes.create_string_buffer(sid), ctypes.c_void_p)
    trustee = TRUSTEE_W(TrusteeForm=TRUSTEE_IS_SID, TrusteeType=TRUSTEE_IS_USER,
                        Trustee=sid_addr)
    grant = EXPLICIT_ACCESS_W(grfAccessPermissions=FILE_ALL_ACCESS,
                              grfAccessMode=GRANT_ACCESS, grfInheritance=0,
                              Trustee=trustee)
    dacl = ctypes.c_void_p()
    res = advapi32.SetEntriesInAclW(1, ctypes.byref(grant), None, ctypes.byref(dacl))
    if res != ERROR_SUCCESS:
        raise OSError(f"could not build the owner-only DACL for {path} "
                      f"(status {res}, winerror {ctypes.get_last_error()})")
    try:
        res = advapi32.SetNamedSecurityInfoW(
            str(path), SE_FILE_OBJECT,
            DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION,
            None, None, dacl, None)
        if res != ERROR_SUCCESS:
            raise OSError(f"could not seal {path}: SetNamedSecurityInfoW failed "
                          f"(status {res}, winerror {ctypes.get_last_error()})")
    finally:
        kernel32.LocalFree(dacl)
    ok, why = is_owner_private(path)
    if not ok:
        raise OSError(f"could not seal {path}: {why}")


# ---- locking -------------------------------------------------------------


class FileLock:
    """Advisory exclusive lock, non-blocking with a bounded wait.

    POSIX uses fcntl.flock; Windows uses msvcrt.locking. If neither is available
    the lock degrades to a no-op rather than breaking single-user workflows.
    """

    def __init__(self, path: Path, timeout: float = 15.0, command: str = "",
                 workspace: str = ""):
        self.path = Path(path)
        self.timeout = timeout
        self.command = command or " ".join(sys.argv)
        self.workspace = workspace
        self._fh = None
        self._locked = False

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if not self.path.exists() or self.path.stat().st_size == 0:
                with open(self.path, "ab") as fh:
                    fh.write(b"0")
            self._fh = open(self.path, "r+b")
        except OSError:
            self._fh = None
            return self

        if os.name == "nt":
            import msvcrt
        else:
            try:
                import fcntl
            except ImportError:
                fcntl = None
        deadline = time.time() + self.timeout
        while True:
            try:
                if os.name == "nt":
                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._locked = True
                self._write_owner()
                break
            except OSError:
                if time.time() > deadline:
                    self._close()
                    raise TimeoutError(
                        f"could not acquire {self.path} within {self.timeout}s "
                        "(another brain process is holding it)"
                    )
                time.sleep(0.05)
        return self

    def __exit__(self, *exc):
        if self._locked and self._fh is not None:
            try:
                self._remove_owner()
                if os.name == "nt":
                    import msvcrt
                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except (OSError, ImportError):
                pass
            finally:
                self._locked = False
        self._close()
        return False

    def _close(self):
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    @property
    def owner_path(self) -> Path:
        return self.path.with_name(self.path.name + ".owner")

    def _write_owner(self):
        atomic_write(self.owner_path, json.dumps({
            "pid": os.getpid(),
            "command": self.command,
            "started_at": now(),
            "host": socket.gethostname(),
            "workspace": self.workspace,
        }, indent=2) + "\n")

    def _remove_owner(self):
        owner = lock_status(self.path).get("owner") or {}
        if owner.get("pid") == os.getpid():
            try:
                self.owner_path.unlink()
            except FileNotFoundError:
                pass


def lock_status(path: Path = None):
    """Read the advisory lock's owner metadata without acquiring the lock."""
    path = Path(path) if path is not None else vault_path() / ".lock"
    owner = read_json(path.with_name(path.name + ".owner"), default=None)
    return {"path": str(path), "locked": bool(owner), "owner": owner or {}}


def lock(timeout: float = 15.0, command: str = "", workspace: str = "") -> FileLock:
    return FileLock(vault_path() / ".lock", timeout=timeout, command=command, workspace=workspace)


def bypass_enabled(spend: bool = True, seat: str = "", action: str = "",
                   workspace: str = "") -> bool:
    """Whether the boundary may be stepped over *right now*.

    A late import keeps this reachable from everywhere without dragging the attestation
    and event machinery into `paths`, which half the vault imports.
    """
    from . import grants
    ok, _ = grants.bypass(seat=seat, action=action, workspace=workspace, spend=spend)
    return ok


def is_windows() -> bool:
    return os.name == "nt"


# ---- workspace cwd -------------------------------------------------------


def usable_cwd(registered_path: str = "") -> tuple:
    """A cwd subprocess can actually start in, plus which choice was made.

    Workspaces registered on another host (e.g. WSL paths like `/mnt/...` copied
    through meta/workspaces.json) are not directories on this one, and
    `subprocess.run(cwd=<missing dir>)` raises OSError instead of running
    anything. Prefer the registered path when it exists here; otherwise fall
    back to the vault root. Returns ("path", "registered"|"vault-fallback").
    """
    if registered_path and os.path.isdir(registered_path):
        return str(Path(registered_path).resolve()), "registered"
    return str(vault_path()), "vault-fallback"


def stdout_utf8() -> None:
    """Keep emoji/box output from crashing on a cp1252 console."""
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass
