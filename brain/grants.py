# -*- coding: utf-8 -*-
"""Human-authorised, single-use bypass grants.

Stepping outside the trust boundary has to be a decision a *person* made. A bare
``BRAIN_BYPASS=1`` is setable by any process at uid 1000, so it authorises nothing.
A grant is minted by the privileged witness behind a password
(``sudo brain-witness grant-bypass``), is bound to one seat, expires, and is destroyed
on first use so it cannot be replayed.
"""

import hashlib
import hmac
import json
import os
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import paths
from . import attest, const


GRANT_KIND = "bypass-grant"
MANDATE_KIND = "council-mandate"
TOKEN_ENV = "BRAIN_BYPASS_GRANT"
# No override: a $BRAIN_WITNESS the holder controls is a $BRAIN_WITNESS=/bin/true, and
# the spend that reports back is the only thing making a grant single-use.
WITNESS = const.WITNESS_BINARY


def grants_dir() -> Path:
    return paths.vault_path() / const.GRANTS_DIR


def _used_dir() -> Path:
    return grants_dir() / "used"


def parse_token(raw: str = "") -> tuple:
    """Split the ``signature.nonce`` string the witness printed."""
    token = (raw or os.environ.get(TOKEN_ENV) or "").strip()
    if not token or "." not in token:
        return "", ""
    sig, _, nonce = token.rpartition(".")
    return sig.strip(), nonce.strip()


def find(nonce: str) -> tuple:
    """(record, path) for a live grant, or (None, None).

    The path is returned beside the record, never inside it: the signed body is hashed
    field by field, so a bookkeeping key parked in the record fails its own attestation.
    """
    if not nonce:
        return None, None
    for path in sorted(grants_dir().glob("grant_*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if str(data.get("nonce") or "") == nonce:
            return data, path
    return None, None


def _expired(grant: dict) -> bool:
    stamp = str(grant.get("expires") or "")
    try:
        when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    return when <= datetime.now(timezone.utc)


def check(seat: str = "", raw_token: str = "") -> tuple[bool, str]:
    """Does this process carry a live grant for *seat*? Says nothing about spending it."""
    sig, nonce = parse_token(raw_token)
    if not nonce:
        return False, f"no grant token in ${TOKEN_ENV}"
    if not sig:
        return False, (f"token carries no signature: a grant is handed over as "
                       f"<signature>.<nonce>, and the record alone proves nothing")
    grant, _ = find(nonce)
    if not grant:
        return False, f"no grant with nonce {nonce[:8]}… on record (already spent?)"
    if grant.get("kind") != GRANT_KIND:
        return False, f"record is a {grant.get('kind')!r}, not a bypass grant"
    state = attest.verify(grant)
    if state != attest.VERIFIED:
        return False, f"grant signature is {state}"
    if str(grant.get(attest.ATTEST_FIELD, {}).get("sig") or "") != sig:
        return False, "grant token does not match the record on disk"
    if _expired(grant):
        return False, f"grant expired at {grant.get('expires')}"
    bound = str(grant.get("seat") or "")
    if not seat or bound != seat:
        return False, f"grant is bound to seat {bound!r}, not {seat or '(none given)'}"
    return True, f"grant {grant.get('grant_id')} for {bound}: {grant.get('reason')}"


def check_or_explain(seat: str = "", raw_token: str = "") -> tuple[bool, str]:
    """`check()`, plus the bootstrap case spelled out so the caller cannot guess."""
    if not attest.installed():
        return False, ("bootstrap trust: grants are minted by the privileged witness, "
                       "which is not installed yet")
    return check(seat, raw_token)


LEGACY_ENV = "BRAIN_BYPASS"


def bypass(seat: str = "", action: str = "", workspace: str = "",
           spend: bool = True) -> tuple[bool, str]:
    """The one question every gate asks: may this process step outside the boundary?

    With trust installed the only answer is a live signed grant, burned as it is used.
    In bootstrap mode a bare ``BRAIN_BYPASS=1`` still works — nothing can mint a grant
    without the witness, so refusing would lock the machine out rather than protect it —
    and it is written to the event stream as exactly what it is: self-granted.
    """
    seat = seat or os.environ.get("BRAIN_AGENT", "").strip()
    if attest.installed():
        return consume(seat, action=action, workspace=workspace) if spend \
            else check(seat)
    if os.environ.get(LEGACY_ENV) == "1":
        _emit("BYPASS_SELF_GRANTED", seat or "?", action, workspace,
              f"{LEGACY_ENV}=1 with no trust root: the caller authorised itself")
        return True, f"{LEGACY_ENV}=1 (bootstrap: self-granted, no human in the loop)"
    return False, f"no {LEGACY_ENV} and no trust root to verify a grant against"


def _retire(grant: dict, path: Path) -> tuple[bool, str]:
    """Take the record out of the live set.

    Normally only root can do this: `grants/` is root-owned precisely so no agent can
    restore, edit or replay a record — which also means the holder cannot spend one alone.
    So the witness does it, and if neither path works the grant is not honoured. A bypass
    that cannot be closed is not single-use.
    """
    try:
        used = _used_dir()
        used.mkdir(parents=True, exist_ok=True)
        path.replace(used / path.name)
        return True, ""
    except OSError:
        pass

    grant_id = str(grant.get("grant_id") or path.stem)
    if not grant_id or any(c in grant_id for c in "/\\\0") or grant_id.startswith("."):
        return False, f"grant id {grant_id!r} is not a bare name"
    argv = ["sudo", "-n", WITNESS, "spend-grant", "--vault", str(paths.vault_path()), grant_id]
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"cannot reach the witness to spend the grant: {exc}"
    if res.returncode != 0:
        return False, ("the witness refused to spend the grant: "
                       + (res.stderr or res.stdout or f"exit {res.returncode}").strip())
    return True, ""


def consume(seat: str = "", raw_token: str = "", action: str = "",
            workspace: str = "") -> tuple[bool, str]:
    """Consume the grant. One use, then it is gone whatever it bought."""
    ok, why = check(seat, raw_token)
    if not ok:
        _emit("BYPASS_DENIED", seat, action, workspace, why)
        return False, why
    grant, path = find(parse_token(raw_token)[1])
    if not grant:
        why = "grant disappeared between check and spend"
        _emit("BYPASS_DENIED", seat, action, workspace, why)
        return False, why
    spent, err = _retire(grant, path)
    if not spent:
        _emit("BYPASS_DENIED", seat, action, workspace, err)
        return False, err
    os.environ.pop(TOKEN_ENV, None)
    _emit("BYPASS_GRANTED", seat, action, workspace, why,
          {"grant_id": grant.get("grant_id"), "reason": grant.get("reason"),
           "expires": grant.get("expires"), "authorised_by_uid": grant.get("authorised_by_uid")})
    return True, why


def _emit(kind: str, seat: str, action: str, workspace: str, detail: str,
          extra: dict = None) -> None:
    from . import events
    payload = {"action": action, "seat": seat, "detail": detail}
    payload.update(extra or {})
    try:
        events.emit(kind, stage="AUTHORIZE", workspace=workspace, actor=f"grant:{seat or '?'}",
                    payload=payload)
    except Exception:
        pass


def list_grants() -> list:
    """Unspent grants on record, with how far they can be trusted."""
    out = []
    for path in sorted(grants_dir().glob("grant_*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        out.append({
            "grant_id": data.get("grant_id"), "seat": data.get("seat"),
            "reason": data.get("reason"), "expires": data.get("expires"),
            "attestation": attest.verify(data), "expired": _expired(data),
        })
    return out


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plus(stamp: str, seconds: int) -> str:
    when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (when + timedelta(seconds=int(seconds))).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- session grants: role- and work-scoped authority for a dispatched agent ----
#
# A bypass grant is a human deciding to step outside the boundary. A session grant is
# the server deciding what a *dispatched worker* may touch inside it: one seat, one
# role, one workspace, one card, one expiry. The token is `sbg_<grant_id>.<secret>`;
# only SHA-256(secret) is on disk, so reading grants/ does not hand out authority.

SESSION_KIND = "session-grant"
SESSION_TOKEN_PREFIX = "sbg_"
SESSION_MAX_LIVE_PER_SEAT = 2
_SESSION_VERIFY_CACHE = {}
_SESSION_VERIFY_LOCK = threading.Lock()


def _valid_session_grant_id(grant_id: str) -> bool:
    value = str(grant_id or "")
    return (len(value) == len("session_") + 16
            and value.startswith("session_")
            and all(ch in "0123456789abcdef" for ch in value[len("session_"):]))


def _token_hash(secret: str) -> str:
    return hashlib.sha256(str(secret or "").encode("utf-8")).hexdigest()


def _session_records() -> list:
    out = []
    for path in sorted(grants_dir().glob("session_*.json")):
        if not _valid_session_grant_id(path.stem):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (isinstance(data, dict)
                and str(data.get("kind") or "") == SESSION_KIND
                and str(data.get("grant_id") or "") == path.stem):
            out.append((data, path))
    return out


def parse_session_token(raw: str = "") -> tuple:
    """Split `sbg_<grant_id>.<secret>`; ('', '') when the token is malformed."""
    token = (raw or os.environ.get(const.SESSION_TOKEN_ENV) or "").strip()
    if not token.startswith(SESSION_TOKEN_PREFIX):
        return "", ""
    grant_id, sep, secret = token[len(SESSION_TOKEN_PREFIX):].partition(".")
    if not sep or not _valid_session_grant_id(grant_id) or not secret:
        return "", ""
    return grant_id, secret


def find_session_grant(grant_id: str) -> tuple:
    """(record, path) for a live session grant, matched on its immutable grant_id."""
    if not _valid_session_grant_id(grant_id):
        return None, None
    path = grants_dir() / f"{grant_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, None
    if isinstance(data, dict) and str(data.get("kind") or "") == SESSION_KIND \
            and str(data.get("grant_id") or "") == grant_id:
        return data, path
    return None, None


def _evict_session_verify_cache(path: Path) -> None:
    try:
        key = str(Path(path).resolve())
    except OSError:
        key = str(path)
    with _SESSION_VERIFY_LOCK:
        _SESSION_VERIFY_CACHE.pop(key, None)


def _verified_session_grant(grant_id: str) -> tuple:
    """Return an attested grant, using stat identity to avoid repeat JSON/OpenSSL work."""
    if not _valid_session_grant_id(grant_id):
        return None, f"no session grant {grant_id[:12]}… on record"
    path = grants_dir() / f"{grant_id}.json"
    key = str(path.resolve())
    try:
        stat = path.stat()
    except OSError:
        _evict_session_verify_cache(path)
        stat = None
    identity = (stat.st_mtime_ns, stat.st_size) if stat is not None else None
    if identity is not None:
        with _SESSION_VERIFY_LOCK:
            cached = _SESSION_VERIFY_CACHE.get(key)
            if cached and cached[:2] == identity:
                return cached[2], ""
            _SESSION_VERIFY_CACHE.pop(key, None)

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _evict_session_verify_cache(path)
        return None, f"no session grant {grant_id[:12]}… on record"
    if (not isinstance(data, dict)
            or str(data.get("kind") or "") != SESSION_KIND
            or str(data.get("grant_id") or "") != grant_id):
        return None, f"no session grant {grant_id[:12]}… on record"
    state = attest.verify(data)
    if state != attest.VERIFIED:
        return None, f"session grant signature is {state}"
    try:
        stat_after = path.stat()
    except OSError:
        _evict_session_verify_cache(path)
        return None, f"no session grant {grant_id[:12]}… on record"
    identity_after = (stat_after.st_mtime_ns, stat_after.st_size)
    if identity is not None and identity_after == identity:
        with _SESSION_VERIFY_LOCK:
            _SESSION_VERIFY_CACHE[key] = (identity_after[0], identity_after[1], data)
    return data, ""


def verify_session_token(raw_token: str = "", workspace: str = "") -> tuple:
    """(True, record) for a valid session token; (False, why) otherwise.

    Checks the record's signature, the token hash and the expiry. `workspace`, when
    given, must match the grant's binding — a token cannot be replayed elsewhere.
    """
    grant_id, secret = parse_session_token(raw_token)
    if not grant_id:
        return False, f"no session grant token in ${const.SESSION_TOKEN_ENV}"
    grant, grant_error = _verified_session_grant(grant_id)
    if not grant:
        return False, grant_error
    if not hmac.compare_digest(_token_hash(secret), str(grant.get("token_hash") or "")):
        return False, "session token does not match the grant on record"
    if _expired(grant):
        return False, f"session grant expired at {grant.get('expires')}"
    bound = str(grant.get("workspace") or "")
    if workspace and bound != workspace:
        return False, (f"session grant is bound to workspace {bound!r}, "
                       f"not {workspace!r}")
    return True, grant


def validate_session_grant_mint(seat: str, role: str, workspace: str,
                                token_hash: str, ttl_seconds: int = 0) -> tuple[bool, str]:
    """Pure gate: everything a mint needs to be true. Also run by the witness.

    The witness only ever sees `token_hash`, so this is the one place that decides
    whether the digest is shaped like the secret it will later be compared against.
    """
    if not (seat and workspace):
        return False, "seat and workspace are required"
    if role not in const.ROLES:
        return False, f"unknown role {role!r}"
    digest = str(token_hash or "")
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        return False, "token_hash must be a 64-character lowercase sha256 hex digest"
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
        return False, "ttl_seconds must be a positive integer"
    if ttl_seconds > const.SESSION_GRANT_MAX_TTL_SECONDS:
        return False, (f"ttl {ttl_seconds}s exceeds the session grant maximum "
                       f"{const.SESSION_GRANT_MAX_TTL_SECONDS}s")
    return True, ""


def _session_witness_args(action: str, request: dict) -> list:
    args = [action, "--vault", str(paths.vault_path())]
    for key in ("grant_id", "seat", "role", "workspace", "task_id", "ttl_seconds",
                "pid", "session_id", "token_hash", "reason"):
        value = request.get(key)
        if value in ("", 0, None, False):
            continue
        args += ["--" + key.replace("_", "-"), str(value)]
    return args


def _witness_session(action: str, request: dict) -> tuple:
    """Ask the privileged witness to mint or revoke a session grant.

    The witness answers with `{"status": "ok", "grant": {...}}` for a mint (the
    `grant` payload is the signed record; the secret never crosses this boundary)
    and `{"status": "ok"}` for a revoke. nt talks over the service pipe; POSIX
    shells out to the sudo'd binary.
    """
    if os.name == "nt":
        from . import witness
        try:
            resp = witness.transact({**request, "action": action})
        except Exception as exc:
            return False, f"witness unreachable: {exc}"
    else:
        argv = const.witness_invocation(_session_witness_args(action, request))
        if not argv:
            return False, "no privileged witness is installed to change session grants"
        try:
            res = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"cannot reach the witness: {exc}"
        if res.returncode != 0:
            return False, ("the witness refused: "
                           + (res.stderr or res.stdout or
                              f"exit {res.returncode}").strip())
        try:
            resp = json.loads(res.stdout or "{}")
        except json.JSONDecodeError:
            return False, "the witness returned no readable response"
    if resp.get("status") != "ok":
        return False, str(resp.get("error") or "witness refused the session grant")
    if action == "mint-session-grant":
        payload = resp.get("grant")
        if not isinstance(payload, dict):
            return False, "the witness returned no session grant record"
        return True, {"grant": payload}
    return True, resp.get("result") or {}


def mint_session_grant(seat: str, role: str, workspace: str = "", task_id: str = "",
                       ttl_seconds: int = 14400, pid: int = 0,
                       session_id: str = "") -> tuple:
    """Mint one role/workspace/task-scoped session token. Returns (ok, payload).

    The secret is generated here and never leaves this process: the witness signs a
    record carrying only its SHA-256, so a compromised witness log hands out nothing.
    """
    from . import workspaces as ws_mod

    seat = str(seat or "").strip().lower()
    seat = const.AGENT_ALIASES.get(seat, seat)
    role = str(role or "").strip()
    task_id = str(task_id or "").strip()
    slug = str(workspace or "").strip() or ws_mod.default_workspace()
    existing = sum(1 for rec, _ in _session_records()
                   if not _expired(rec)
                   and str(rec.get("workspace") or "") == slug
                   and str(rec.get("task_id") or "") == task_id
                   and str(rec.get("seat") or "") == seat)
    if existing >= SESSION_MAX_LIVE_PER_SEAT:
        return False, (f"{existing} live session grants already exist for "
                       f"({slug}, {task_id}, {seat}); the maximum is "
                       f"{SESSION_MAX_LIVE_PER_SEAT}")

    secret = os.urandom(32).hex()
    token_hash = _token_hash(secret)
    ok, why = validate_session_grant_mint(seat, role, slug, token_hash, ttl_seconds)
    if not ok:
        return False, why
    if attest.installed() and not attest.signer_identity_ok():
        ok, payload = _witness_session("mint-session-grant", {
            "token_hash": token_hash, "seat": seat,
            "role": role, "workspace": slug, "task_id": task_id,
            "ttl_seconds": int(ttl_seconds), "pid": int(pid or 0),
            "session_id": str(session_id or "")})
        if not ok:
            return False, payload
        signed = payload.get("grant")
        if not hmac.compare_digest(str(signed.get("token_hash") or ""), token_hash):
            return False, "the witness signed a different token hash than requested"
        grant_id = str(signed.get("grant_id") or "")
        if not _valid_session_grant_id(grant_id):
            return False, "the witness returned an invalid session grant id"
        raw_token = f"{SESSION_TOKEN_PREFIX}{grant_id}.{secret}"
        return True, {"token": raw_token, "grant": signed}

    grant_id = f"session_{os.urandom(8).hex()}"
    stamp = _stamp()
    record = {
        "kind": SESSION_KIND,
        "grant_id": grant_id,
        "token_hash": token_hash,
        "seat": seat,
        "role": role,
        "workspace": slug,
        "task_id": task_id,
        "pid": int(pid or 0),
        "session_id": str(session_id or ""),
        "issued": stamp,
        "expires": _plus(stamp, ttl_seconds),
        "minted_by": attest.mode(),
    }
    try:
        signed = attest.sign(record)
    except Exception as exc:
        return False, f"signing failed: {exc}"
    grants_dir().mkdir(parents=True, exist_ok=True)
    grant_id = str(signed.get("grant_id") or "")
    if not _valid_session_grant_id(grant_id):
        return False, "local signer returned an invalid session grant id"
    raw_token = f"{SESSION_TOKEN_PREFIX}{grant_id}.{secret}"
    (grants_dir() / f"{grant_id}.json").write_text(
        json.dumps(signed, indent=2), encoding="utf-8")
    _emit("SESSION_GRANT_MINTED", seat, f"session-grant:{role}", slug,
          f"{grant_id}: {seat} as {role} on {task_id}",
          {"grant_id": grant_id, "task_id": task_id, "role": role,
           "expires": record["expires"]})
    return True, {"token": raw_token, "grant": signed}


def _retire_session_file(path: Path, grant_id: str = "") -> tuple:
    """Move a session grant out of the live set; fall back to the witness."""
    _evict_session_verify_cache(path)
    try:
        used = _used_dir()
        used.mkdir(parents=True, exist_ok=True)
        path.replace(used / path.name)
        return True, ""
    except OSError:
        pass

    gid = grant_id or path.stem
    if not _valid_session_grant_id(gid):
        return False, f"session grant id {gid!r} is not a bare name"
    ok, payload = _witness_session("revoke-session-grant", {"grant_id": gid})
    return ok, ("" if ok else payload)


def revoke_session_grant(grant_id: str, reason: str = "session_ended",
                         seat: str = "", task_id: str = "",
                         workspace: str = "") -> tuple:
    """Revoke one session grant by id. One-directional and idempotent.

    A grant that is no longer live is already in the state the caller asked for, so
    the second call succeeds without touching anything. Selectors that are given must
    match the binding — a revoker cannot guess its way into another seat's grant.
    """
    grant_id = str(grant_id or "").strip()
    if not _valid_session_grant_id(grant_id):
        return False, f"session grant id {grant_id!r} is not a bare name"
    _evict_session_verify_cache(grants_dir() / f"{grant_id}.json")
    rec, path = find_session_grant(grant_id)
    if not rec:
        return True, f"already revoked: {grant_id}"
    for field, wanted in (("seat", seat), ("task_id", task_id),
                          ("workspace", workspace)):
        if wanted and str(rec.get(field) or "") != str(wanted):
            return False, (f"session grant {grant_id} is bound to {field} "
                           f"{rec.get(field)!r}, not {wanted!r}")
    ok, err = _retire_session_file(path, grant_id)
    if ok:
        _emit("SESSION_GRANT_REVOKED", str(rec.get("seat") or ""), "revoke",
              str(rec.get("workspace") or ""), f"{grant_id} revoked: {reason}",
              {"grant_id": grant_id, "task_id": rec.get("task_id"),
               "reason": reason})
    return ok, err


def revoke_session_grants_for(seat: str = "", workspace: str = "", task_id: str = "",
                              pid: int = 0, reason: str = "session_ended") -> list:
    """Revoke every live grant matching the given selectors; return their ids.

    Anti-wipe: blank selectors must never mean "the whole workspace". With no
    seat, task or pid there is nothing this call was asked to target.
    """
    seat = str(seat or "").strip()
    task_id = str(task_id or "").strip()
    pid = int(pid or 0)
    if not seat and not task_id and not pid:
        return []
    revoked = []
    for rec, path in _session_records():
        if seat and str(rec.get("seat") or "") != seat:
            continue
        if task_id and str(rec.get("task_id") or "") != task_id:
            continue
        if pid and int(rec.get("pid") or 0) != pid:
            continue
        if workspace and str(rec.get("workspace") or "") != workspace:
            continue
        grant_id = str(rec.get("grant_id") or "")
        ok, _ = _retire_session_file(path, grant_id)
        if not ok:
            continue
        revoked.append(grant_id)
        _emit("SESSION_GRANT_REVOKED", str(rec.get("seat") or ""), "reap",
              str(rec.get("workspace") or ""), f"{grant_id} reaped: {reason}",
              {"grant_id": grant_id, "task_id": rec.get("task_id"), "pid": pid,
               "reason": reason})
    return revoked


def sweep_expired_session_grants(workspace: str = "", is_pid_alive=None) -> list:
    """Retire expired (or dead-process) session grants; return the ids swept.

    `is_pid_alive` lets the caller supply the platform's liveness check (never
    assumed here) so a dispatch that died without running its reaper still loses
    its authority.
    """
    swept = []
    for rec, path in _session_records():
        if workspace and str(rec.get("workspace") or "") != workspace:
            continue
        pid = int(rec.get("pid") or 0)
        dead = bool(pid and is_pid_alive and not is_pid_alive(pid))
        if not _expired(rec) and not dead:
            continue
        grant_id = str(rec.get("grant_id") or "")
        ok, _ = _retire_session_file(path, grant_id)
        if ok:
            swept.append(grant_id)
    return swept


def list_session_grants(workspace: str = "", task_id: str = "", seat: str = "") -> list:
    """Live session grants, without secrets, with how far they can be trusted."""
    out = []
    for rec, _ in _session_records():
        if workspace and str(rec.get("workspace") or "") != workspace:
            continue
        if task_id and str(rec.get("task_id") or "") != task_id:
            continue
        if seat and str(rec.get("seat") or "") != seat:
            continue
        out.append({
            "grant_id": rec.get("grant_id"), "seat": rec.get("seat"),
            "role": rec.get("role"), "workspace": rec.get("workspace"),
            "task_id": rec.get("task_id"), "pid": rec.get("pid"),
            "session_id": rec.get("session_id"), "expires": rec.get("expires"),
            "attestation": attest.verify(rec), "expired": _expired(rec),
        })
    return out


def _mandate_records(include_used: bool = False) -> list:
    paths = sorted(grants_dir().glob("mandate_*.json"))
    if include_used:
        paths += sorted(_used_dir().glob("mandate_*.json"))
    out = []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if str(data.get("kind") or "") == MANDATE_KIND:
            out.append((data, path))
    return out


def mandate_count(decision_id: str) -> int:
    """Every mandate ever minted for this decision, burned or not."""
    return sum(1 for rec, _ in _mandate_records(include_used=True)
               if str(rec.get("decision_id") or "") == decision_id)


def find_mandate(seat: str, source: str, target: str, task_id: str, role: str,
                 workspace: str) -> tuple:
    for rec, path in _mandate_records():
        route = rec.get("route") or {}
        if (str(rec.get("seat") or "") == seat
                and str(rec.get("task_id") or "") == task_id
                and str(rec.get("role") or "") == role
                and str(rec.get("workspace") or "") == workspace
                and str(route.get("from") or "") == source
                and str(route.get("to") or "") == target):
            return rec, path
    return None, None


def check_mandate(seat: str, source: str, target: str, task_id: str, role: str,
                  workspace: str) -> tuple:
    """Is there a live, attested mandate for this exact tuple? Spends nothing."""
    if not (seat and source and target and task_id and role and workspace):
        return False, "council-mandate needs seat, route, task, role and workspace named"
    rec, _ = find_mandate(seat, source, target, task_id, role, workspace)
    if not rec:
        return False, "no live council-mandate for this exact (seat, role, task, route)"
    state = attest.verify(rec)
    if state != attest.VERIFIED:
        return False, f"council-mandate signature is {state}"
    if _expired(rec):
        return False, f"council-mandate expired at {rec.get('expires')}"
    return True, (f"decision {rec.get('decision_id')} elected {seat} as {role} "
                  f"for {task_id} on {source}->{target}")


def consume_mandate(seat: str, source: str, target: str, task_id: str, role: str,
                    workspace: str) -> tuple:
    """Burn a mandate. One route, then it is gone whatever it bought."""
    ok, why = check_mandate(seat, source, target, task_id, role, workspace)
    if not ok:
        return False, why
    rec, path = find_mandate(seat, source, target, task_id, role, workspace)
    if not rec:
        return False, "council-mandate disappeared between check and spend"
    spent, err = _retire(rec, path)
    if not spent:
        return False, err
    _emit("MANDATE_BURNED", seat, f"route:{source}->{target}", workspace, why,
          {"decision_id": rec.get("decision_id"), "task_id": task_id})
    return True, why


def validate_mandate_mint(decision: dict, seat: str, role: str, source: str,
                          target: str, ttl_seconds: int, policy: dict,
                          existing_count: int) -> tuple:
    """Pure gate: everything a mint needs to be true. Also run by the witness."""
    if not isinstance(decision, dict) or decision.get("status") != "AUTHORIZED":
        return False, "decision is not AUTHORIZED"
    if attest.verify(decision) != attest.VERIFIED:
        return False, "decision is not witness-attested"
    if not policy:
        return False, "no council_grants policy declared in topology.yaml"
    if existing_count >= int(policy.get("max_mandates_per_decision") or 0):
        return False, "policy maximum for mandates per decision reached"
    if str((decision.get("elected_roles") or {}).get(seat) or "") != role:
        return False, f"decision did not elect {seat!r} as {role!r}"
    if role not in const.ROLES:
        return False, f"unknown role {role!r}"
    if role not in (policy.get("allowed_roles") or []):
        return False, f"policy does not allow role {role!r}"
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
        return False, "ttl_seconds must be a positive integer"
    if ttl_seconds > int(policy.get("max_ttl_seconds") or 0):
        return False, (f"ttl {ttl_seconds}s exceeds policy maximum "
                       f"{policy.get('max_ttl_seconds')}s")
    if existing_count >= int(policy.get("max_mandates_per_decision") or 0):
        return False, "policy maximum for mandates per decision reached"
    if not (seat and source and target):
        return False, "seat, source and target are required"
    return True, ""


def mint_council_mandate(decision_id: str, seat: str, role: str, source: str,
                         target: str, ttl_seconds: int = 600,
                         workspace: str = "") -> tuple:
    """Mint one scoped, single-use mandate from an attested AUTHORIZED decision."""
    from . import deliberation, topology, workspaces as ws_mod

    slug = workspace or ws_mod.default_workspace()
    if attest.installed():
        pinned, detail = topology.policy_is_pinned(paths.vault_path(), slug)
        if not pinned:
            return False, f"council_grants policy is not operator-pinned: {detail}"
    decision = deliberation.load_decision(decision_id, slug)
    if not decision:
        return False, f"no decision {decision_id} on record"
    policy = topology.council_policy(slug)
    ok, why = validate_mandate_mint(decision, seat, role, source, target,
                                    ttl_seconds, policy, mandate_count(decision_id))
    if not ok:
        return False, why
    if attest.installed() and not attest.signer_identity_ok():
            from . import witness
            try:
                resp = witness.transact({
                    "action": "mint-council-mandate", "workspace": slug,
                    "decision_id": decision_id, "seat": seat, "role": role,
                    "source": source, "target": target,
                    "ttl_seconds": int(ttl_seconds),
                })
            except Exception as exc:
                return False, f"witness unreachable: {exc}"
            if resp.get("status") != "ok" or not isinstance(resp.get("mandate"), dict):
                return False, str(resp.get("error") or "witness refused the mint")
            return True, resp["mandate"]

    task_id = str(decision.get("task_id") or "")
    if not task_id:
        return False, "decision does not name a task"
    nonce = os.urandom(16).hex()
    stamp = _stamp()
    record = {
        "kind": MANDATE_KIND,
        "grant_id": f"mandate_{nonce[:12]}",
        "nonce": nonce,
        "decision_id": decision_id,
        "task_id": task_id,
        "seat": seat,
        "role": role,
        "route": {"from": source, "to": target},
        "workspace": slug,
        "issued": stamp,
        "expires": _plus(stamp, ttl_seconds),
        "single_use": True,
        "minted_by": attest.mode(),
    }
    try:
        signed = attest.sign(record)
    except Exception as exc:
        return False, f"signing failed: {exc}"
    grants_dir().mkdir(parents=True, exist_ok=True)
    path = grants_dir() / f"{record['grant_id']}.json"
    path.write_text(json.dumps(signed, indent=2), encoding="utf-8")
    _emit("MANDATE_MINTED", seat, f"route:{source}->{target}", slug,
          f"decision {decision_id}: {seat} as {role} on {source}->{target}",
          {"decision_id": decision_id, "task_id": task_id,
           "expires": record["expires"]})
    return True, signed


def list_mandates(workspace: str = "") -> list:
    """Live council-mandates, with how far they can be trusted."""
    out = []
    for rec, _ in _mandate_records():
        if workspace and str(rec.get("workspace") or "") != workspace:
            continue
        out.append({
            "grant_id": rec.get("grant_id"), "decision_id": rec.get("decision_id"),
            "task_id": rec.get("task_id"), "seat": rec.get("seat"),
            "role": rec.get("role"), "route": rec.get("route"),
            "expires": rec.get("expires"), "attestation": attest.verify(rec),
            "expired": _expired(rec),
        })
    return out


def status(workspace: str = "") -> dict:
    seat = os.environ.get("BRAIN_AGENT", "").strip()
    ok, why = check_or_explain(seat)
    return {"carries_grant": ok, "detail": why, "seat": seat,
            "unspent": len(list_grants()), "trust_mode": attest.mode()}
