# -*- coding: utf-8 -*-
"""Mission Control API.

Differences from the previous server worth calling out:

* no fabricated telemetry. `daemon_active` comes from the daemon heartbeat, log
  timestamps come from the log file's mtime (they used to be `now()` at page load),
  and `tokenCost`/`hasWarning` are gone rather than hardcoded per task.
* threading server instead of a serialised one, bound to localhost by default.
* refusals are returned as HTTP 409 with the reason, so the UI shows "this move needs
  review evidence" instead of silently succeeding.
* every list endpoint accepts `?workspace=`; `/api/workspaces` describes the scopes.
"""

import io
import copy
import hmac
import json
import mimetypes
import os
import secrets
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from email.message import Message
from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler
from http.server import ThreadingHTTPServer as _BaseHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlparse

from . import paths
from . import (agents, board, const, coordination, daemon, deliberation, dispatch, ecc,
               events, goals, grants, knowledge, l0, maintenance, messaging, seats,
               squad, store, workspaces as ws_mod)
from .errors import (BrainError, CycleDetectedError, DeliberationGate, LeaseConflict, NotFound,
                    ReviewGate)
from .paths import lock, lock_status, now, parse_ts, seal_private, stamp, stdout_utf8

PORT = int(os.environ.get("PORT", "8000"))
HOST = os.environ.get("BRAIN_HOST", "127.0.0.1")
def dist_dir() -> Path:
    return paths.vault_path() / "dist"
VERBOSE = os.environ.get("BRAIN_HTTP_VERBOSE") == "1"
TOKEN_NAME = "http-token"
SESSION_NAME = "http-session"
DEFAULT_ALLOWED_ORIGINS = ("http://localhost:3000", "http://127.0.0.1:3000")
HTTP_LOCK_TIMEOUT = float(os.environ.get("BRAIN_HTTP_LOCK_TIMEOUT", "0.25"))
SESSION_COOKIE = "brain_session"
SESSION_MAX_AGE = 43200  # served dashboard lives for this long after page load
_SECRET_CACHE = {}
_SECRET_CACHE_LOCK = threading.Lock()
_SESSION_RECORD_CACHE = {}
_SESSION_RECORD_CACHE_LOCK = threading.Lock()
_INDEX_INIT_PATHS = set()
_INDEX_INIT_LOCK = threading.RLock()


@contextmanager
def _cached_index_initialization():
    """Avoid repeating SQLite schema setup during a hot MCP mutation burst."""
    from . import index

    with _INDEX_INIT_LOCK:
        original_init = index.init

        def init_once_per_database():
            with _INDEX_INIT_LOCK:
                path = paths.db_path()
                key = str(path.resolve())
                try:
                    stat = path.stat()
                except OSError:
                    stat = None
                if key in _INDEX_INIT_PATHS and stat is not None and stat.st_size:
                    return
                original_init()
                _INDEX_INIT_PATHS.add(key)

        index.init = init_once_per_database
        try:
            yield
        finally:
            index.init = original_init


def _persisted_secret(name: str) -> str:
    """The engine's private secret at .trust/<name>: owned exclusively by the
    current user, and re-sealed on every read.

    W1d: the seal is a real DACL on nt (os.chmod is a no-op there), applied
    idempotently on the existing path as well as on create — a file created
    by an older engine version stays leaked forever otherwise, and this vault
    already had all of its secrets on disk. Fails closed: if the DACL cannot
    be applied, the error stops the request; a file that pretends to be
    protected is worse than no file.
    """
    path = paths.vault_path() / ".trust" / name
    key = str(path.resolve())
    with _SECRET_CACHE_LOCK:
        while True:
            try:
                stat = path.stat()
            except OSError:
                stat = None
            cached = _SECRET_CACHE.get(key)
            if stat is not None and cached \
                    and cached[:2] == (stat.st_mtime_ns, stat.st_size) and cached[2]:
                return cached[2]
            _SECRET_CACHE.pop(key, None)

            try:
                value = path.read_text(encoding="utf-8").strip()
            except OSError:
                value = ""
            if value:
                seal_private(path)
                stat = path.stat()
                _SECRET_CACHE[key] = (stat.st_mtime_ns, stat.st_size, value)
                return value
            path.parent.mkdir(parents=True, exist_ok=True)
            value = secrets.token_urlsafe(32)
            try:
                fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                try:
                    if path.read_text(encoding="utf-8").strip():
                        continue  # the concurrent creator landed its value; re-read
                except OSError:
                    pass
                try:
                    path.unlink()  # a create interrupted before the secret landed
                except OSError:
                    pass  # its owner still holds the handle; its write wins shortly
                continue
            # Seal while the file has no secret yet — the no-secret window inherits
            # the vault's DACL and says nothing a copy could use — then write into
            # the sealed DACL.
            try:
                seal_private(path)
            finally:
                os.close(fd)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(value + "\n")
            stat = path.stat()
            _SECRET_CACHE[key] = (stat.st_mtime_ns, stat.st_size, value)
            return value


def token_path():
    return paths.vault_path() / ".trust" / TOKEN_NAME


def ensure_token() -> str:
    """Create one local-only bearer token without ever rendering it to output."""
    return _persisted_secret(TOKEN_NAME)


def session_value() -> str:
    """The dashboard cookie secret is persisted like the bearer token, so any
    serve process on the port honours what any other process issued."""
    return _persisted_secret(SESSION_NAME)


def allowed_origins() -> tuple:
    raw = os.environ.get("BRAIN_HTTP_ALLOWED_ORIGINS", "")
    if not raw:
        return DEFAULT_ALLOWED_ORIGINS
    return tuple(origin.strip() for origin in raw.split(",") if origin.strip())


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clamp_int(value, default=0, min_val=0, max_val=50):
    val = _int(value, default)
    if val < min_val:
        return min_val
    if val > max_val:
        return max_val
    return val


def _flag(value):
    return str(value if value is not None else "").lower() in ("1", "true", "yes")


class ThreadingHTTPServer(_BaseHTTPServer):
    """One port, one listener — and no tracebacks for browsers that hang up.

    stdlib sets SO_REUSEADDR, which on nt lets a second bind steal the port
    instead of failing, so the OSError branch in main() never runs and two
    serves coexist silently. Keep reuse only where it means TIME_WAIT
    tolerance, and swallow the connection errors an aborting browser raises.
    """

    allow_reuse_address = sys.platform != "win32"
    QUIET_CLIENT_ERRORS = (ConnectionAbortedError, ConnectionResetError,
                           BrokenPipeError)

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, self.QUIET_CLIENT_ERRORS):
            print(f"{client_address[0]}: client disconnected mid-response "
                  f"({type(exc).__name__})", file=sys.stderr)
            return
        super().handle_error(request, client_address)


class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"SecondBrain/{__import__('brain').__version__}"

    # ---- plumbing ----

    def log_message(self, fmt, *args):
        if VERBOSE:
            sys.stderr.write("[http] " + (fmt % args) + "\n")

    def _loopback_client(self) -> bool:
        return self.client_address[0] in ("127.0.0.1", "::1")

    def _origin_allowed(self, origin: str) -> bool:
        """A browser is same-origin when its Origin matches the Host we are serving.

        evil.com cannot make the browser claim a 127.0.0.1 origin, so Host
        equality is the standard CSRF check; the explicit allow-list covers the
        Vite dev proxy whose port differs from ours.
        """
        if origin in allowed_origins():
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return False
        try:
            parsed = urlparse(origin)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                return False
            host_parsed = urlparse("//" + host)
            if not host_parsed.hostname:
                return False
        except ValueError:
            return False
        origin_port = parsed.port or (443 if parsed.scheme == "https" else 80)
        host_port = host_parsed.port or 80
        return (parsed.hostname.lower() == host_parsed.hostname.lower()
                and origin_port == host_port)

    def _mcp_host_allowed(self) -> bool:
        """Accept local MCP hosts and explicit operator configured host aliases."""
        host = str(self.headers.get("Host") or "").strip().lower()
        if not host:
            return False
        try:
            parsed = urlparse("//" + host)
            hostname = (parsed.hostname or "").lower()
            port = parsed.port
        except ValueError:
            return False
        if (not hostname or parsed.username is not None or parsed.password is not None
                or parsed.path or parsed.query or parsed.fragment):
            return False
        if hostname in ("127.0.0.1", "localhost", "::1"):
            return True
        configured = os.environ.get("BRAIN_HTTP_ALLOWED_HOSTS", "")
        for item in configured.split(","):
            allowed = item.strip().lower()
            if not allowed:
                continue
            if host == allowed:
                return True
            try:
                allowed_parsed = urlparse("//" + allowed)
                allowed_host = (allowed_parsed.hostname or "").lower()
                allowed_port = allowed_parsed.port
            except ValueError:
                continue
            if (allowed_host and not allowed_parsed.username and not allowed_parsed.password
                    and not allowed_parsed.path and not allowed_parsed.query
                    and not allowed_parsed.fragment and hostname == allowed_host
                    and (allowed_port is None or allowed_port == port)):
                return True
        return False

    def _mcp_bearer_authorized(self):
        """Authenticate /mcp without the dashboard cookie fallback."""
        origin = self.headers.get("Origin")
        if origin and not self._origin_allowed(origin):
            self._error(BrainError("origin is not allowed"), status=403)
            return None
        if not self._mcp_host_allowed():
            self._error(BrainError("Host is not allowed for MCP"), status=403)
            return None
        principal, auth_err = self._resolve_bearer_principal()
        if auth_err is not None or principal is None:
            self._error(BrainError(auth_err or "bearer token required"), status=401)
            return None
        return principal

    def _mcp_response(self, status, payload=None, headers=None):
        body = (b"" if payload is None else
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        self.send_response(status)
        if payload is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        for name, value in (headers or {}).items():
            self.send_header(name, str(value))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _mcp_invoke_api(self, method, path, query, body):
        """Run an existing API route in-process and capture its normal payload.

        The adapter reuses do_GET/do_POST and their policy gates while replacing
        only request framing, response output, and the nested lock. A mutation's
        one authoritative lock is acquired by the MCP dispatcher with its tool
        name before this method is entered.
        """
        if method in ("POST", "DELETE", "PATCH", "PUT"):
            self.__class__._mc_cache = {}
        saved = {name: getattr(self, name) for name in
                 ("path", "command", "headers", "rfile", "_send", "_busy",
                  "_mutation_lock")}
        params = {key: value for key, value in (query or {}).items()
                  if value not in ("", None, False)}
        target = path
        if params:
            target += "?" + urlencode(params, doseq=True)
        wire_body = json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
        headers = Message()
        for name in ("Authorization", "Host", "Origin"):
            value = saved["headers"].get(name)
            if value:
                headers[name] = value
        headers["Content-Length"] = str(len(wire_body))
        result = {"status": 500, "payload": {"error": "in-process route returned no response"}}

        def capture(payload, status=200, content_type="application/json; charset=utf-8"):
            if getattr(self, "command", "") in ("POST", "DELETE", "PATCH", "PUT"):
                self.__class__._mc_cache = {}
            result["status"] = status
            result["payload"] = payload

        def capture_busy(exc):
            result["status"] = 503
            result["payload"] = {"error": str(exc), "type": type(exc).__name__}

        try:
            self.path = target
            self.command = method
            self.headers = headers
            self.rfile = io.BytesIO(wire_body)
            self._send = capture
            self._busy = capture_busy
            self._mutation_lock = lambda *args, **kwargs: nullcontext()
            init_cache = (_cached_index_initialization()
                          if method in ("POST", "DELETE", "PATCH", "PUT")
                          else nullcontext())
            with init_cache:
                if method == "GET":
                    self.do_GET()
                else:
                    self.do_POST()
            return result["status"], result["payload"]
        finally:
            for name, value in saved.items():
                setattr(self, name, value)

    def _session_ok(self) -> bool:
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        supplied = cookie.get(SESSION_COOKIE)
        return bool(supplied) and hmac.compare_digest(supplied.value, session_value())

    def _set_session_cookie(self):
        # The cookie is only handed to loopback clients; the server binds
        # loopback by default and the served page is the only consumer.
        if not self._loopback_client():
            return
        self.send_header(
            "Set-Cookie",
            f"{SESSION_COOKIE}={session_value()}; Path=/; HttpOnly; "
            f"SameSite=Strict; Max-Age={SESSION_MAX_AGE}")

    def end_headers(self):
        origin = self.headers.get("Origin")
        if origin and self._origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        super().end_headers()

    def do_OPTIONS(self):
        origin = self.headers.get("Origin")
        if origin and not self._origin_allowed(origin):
            return self._error(BrainError("origin is not allowed"), status=403)
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _mutation_authorized(self):
        """Reject browser CSRF first, then verify a local credential.

        A foreign Origin is refused before any credential is compared. Browser
        pages served by `brain serve` may authenticate with the loopback session
        cookie; CLI, MCP and curl callers keep using the bearer token exactly
        as before.
        """
        origin = self.headers.get("Origin")
        if origin and not self._origin_allowed(origin):
            self._error(BrainError("origin is not allowed"), status=403)
            return None
        if origin and self._session_ok():
            return {"kind": "operator", "auth": "cookie"}
        principal, auth_err = Handler._resolve_bearer_principal(self)
        fallback = ("browser session or bearer token required" if origin
                    else "bearer token required")
        if auth_err is not None:
            message = auth_err if auth_err != "invalid bearer token" else fallback
            self._error(BrainError(message), status=401)
            return None
        if principal is not None:
            return principal
        self._error(BrainError(fallback), status=401)
        return None

    def _resolve_bearer_principal(self):
        """Resolve an operator token or an attested role/workspace session token."""
        request_principal = getattr(self, "_request_principal", None)
        if request_principal is not None:
            # The MCP request authenticated once before dispatch. Reuse that identity
            # only while its mapped REST call runs inside the same HTTP request.
            return request_principal, None
        supplied = str(self.headers.get("Authorization", "") or "").strip()
        if not supplied:
            return None, None
        if not supplied.startswith("Bearer "):
            return None, "invalid bearer token"
        raw = supplied[len("Bearer "):].strip()
        if raw.startswith(grants.SESSION_TOKEN_PREFIX):
            valid, record = grants.verify_session_token(raw)
            if not valid:
                return None, str(record or "invalid session token")
            return {
                "kind": "session",
                "grant_id": str(record.get("grant_id") or ""),
                "seat": str(record.get("seat") or ""),
                "role": str(record.get("role") or ""),
                "workspace": str(record.get("workspace") or ""),
                "task_id": str(record.get("task_id") or ""),
            }, None
        from . import app
        if app.verify_token(supplied, ensure_token()):
            return {"kind": "operator", "auth": "token"}, None
        return None, "invalid bearer token"

    def _token_actor(self, body=None):
        """A body can name a target agent; the token's serving seat is the actor. Delegated to app.resolve_actor."""
        from . import app
        return app.resolve_actor(body=body)

    def _send(self, payload, status=200, content_type="application/json; charset=utf-8"):
        if getattr(self, "command", "") in ("POST", "DELETE", "PATCH", "PUT"):
            self.__class__._mc_cache = {}
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload, indent=2).encode("utf-8")
        else:
            body = str(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, exc, status=400):
        self._send({"error": str(exc), "type": type(exc).__name__}, status=status)

    def _busy(self, exc):
        body = json.dumps({"error": str(exc), "type": type(exc).__name__,
                           "holder": lock_status()["owner"]}).encode("utf-8")
        self.send_response(503)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Retry-After", "1")
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = _int(self.headers.get("Content-Length"), 0)
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError as exc:
            raise BrainError(f"invalid JSON body: {exc}")

    def _query(self):
        return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}

    def _workspace(self, query=None):
        query = query if query is not None else self._query()
        return query.get("workspace", "")

    def _all_workspaces(self, query=None):
        query = query if query is not None else self._query()
        return str(query.get("all", "")).lower() in ("1", "true", "yes")

    def _require_scope(self, query):
        """A scoped list must be asked a scoped question, never answered with a
        silent default-workspace subset."""
        if "workspace" not in query and not self._all_workspaces(query):
            raise BrainError("workspace parameter is required: pass "
                             "workspace=<slug> for one workspace or all=1 for "
                             "every workspace")

    def _mutation_lock(self, method, path, workspace=""):
        from . import app
        return app.mutation_context(command=f"HTTP {method} {path}", workspace=workspace,
                                    timeout=HTTP_LOCK_TIMEOUT)

    @staticmethod
    def _session_get_tool(path):
        return {
            "/agent/bootstrap": "brain_bootstrap",
            "/api/brief": "brain_brief",
            "/api/session/brief": "brain_brief",
            "/api/workspaces": "brain_workspaces",
            "/api/status": "brain_status",
            "/api/runs": "brain_runs",
            "/api/tasks": "brain_tasks",
            "/api/specs": "brain_specs",
            "/api/claims": "brain_recall",
            "/api/recall": "brain_recall",
            "/api/leases": "brain_sessions",
            "/api/handoffs": "brain_sessions",
            "/api/context": "brain_read",
            "/api/notes": "brain_read",
            "/api/squad": "brain_squad",
            "/api/seats": "brain_role",
            "/api/seat": "brain_role",
            "/api/sessions": "brain_sessions",
            "/api/check-files": "brain_check_files",
            "/api/whoami": "brain_whoami",
            "/api/doctor": "brain_doctor",
            "/api/next": "brain_next",
            "/api/route": "brain_route",
            "/api/models": "brain_models",
            "/api/verify": "brain_verify",
            "/api/related": "brain_related",
            "/api/mission-control/state": "brain_mission_control_state",
            "/api/mission-control/projection": "brain_mission_control_state",
            "/api/mission-control/capabilities": "brain_capabilities",
        }.get(path)

    @staticmethod
    def _session_post_tool(path):
        if path == "/api/tasks":
            return "brain_task_create"
        if path.startswith("/api/tasks/") and path.endswith("/move"):
            return "brain_move"
        if path == "/api/dispatch":
            return "brain_dispatch"
        if path == "/api/auto-cycle":
            return "brain_auto_cycle"
        if path == "/api/claims":
            return "brain_claim"
        if path == "/api/notes":
            return "brain_post"
        if path in ("/api/squad", "/api/squad/role", "/api/squad/claim"):
            return "brain_squad"
        if path == "/api/squad/auto":
            return "brain_squad"
        if path == "/api/sweep":
            return "brain_sweep"
        if path == "/api/sessions":
            return "brain_start"
        if path.startswith("/api/sessions/") and path.endswith("/update"):
            return "brain_update"
        if path.startswith("/api/sessions/") and path.endswith("/reserve"):
            return "brain_reserve"
        if path.startswith("/api/sessions/") and path.endswith("/end"):
            return "brain_end"
        if path.startswith("/api/claims/") and path.endswith("/elevate"):
            return "brain_elevate"
        if path.startswith("/api/claims/") and path.endswith("/review"):
            return "brain_review"
        if path.startswith("/api/claims/") and path.endswith("/dispute"):
            return "brain_dispute"
        if path.startswith("/api/claims/") and path.endswith("/supersede"):
            return "brain_supersede"
        if path == "/api/promote":
            return "brain_promote"
        if path == "/api/specs":
            return "brain_spec_create"
        if path == "/api/workspaces":
            return "brain_workspaces"
        return None

    @staticmethod
    def _session_record(session_id, workspace):
        """Load a session record with a stat-checked in-process hot cache."""
        path = store.record_path("sessions", session_id, workspace)
        key = str(path.resolve())
        try:
            stat_before = path.stat()
        except OSError:
            with _SESSION_RECORD_CACHE_LOCK:
                _SESSION_RECORD_CACHE.pop(key, None)
            found = store.find_record("sessions", session_id, [workspace])
            return found[1] if found else None
        identity = (stat_before.st_mtime_ns, stat_before.st_size)
        with _SESSION_RECORD_CACHE_LOCK:
            cached = _SESSION_RECORD_CACHE.get(key)
            if cached and cached[:2] == identity:
                return copy.deepcopy(cached[2])
            _SESSION_RECORD_CACHE.pop(key, None)
        found = store.find_record("sessions", session_id, [workspace])
        if not found:
            return None
        try:
            stat_after = path.stat()
        except OSError:
            return found[1]
        identity_after = (stat_after.st_mtime_ns, stat_after.st_size)
        if identity_after == identity:
            with _SESSION_RECORD_CACHE_LOCK:
                _SESSION_RECORD_CACHE[key] = (
                    identity_after[0], identity_after[1], copy.deepcopy(found[1]))
        return found[1]

    def _update_session_cached(self, session_id, body, workspace):
        """Apply the normal session update with its disk read served by the stat cache."""
        workspace = workspace or ws_mod.default_workspace()
        session = self._session_record(session_id, workspace)
        if not session:
            raise NotFound(f"session {session_id} not found")
        if session["fm"].get("status") != coordination.ACTIVE:
            raise BrainError(
                f"session {session_id} is {session['fm'].get('status')}, not active")
        coordination._may_touch(session, workspace, "update")
        targets = coordination._split(body.get("files", ""))
        if targets:
            conflicts = coordination._conflicts(
                targets, [workspace], exclude_session=session_id,
                worktree=session["fm"].get("worktree", ""))
            if conflicts:
                raise LeaseConflict([path for path, _ in conflicts], conflicts[0][1]["agent"])
            session["fm"]["files"] = targets
        extend_lease = _int(body.get("extend_lease_mins"))
        if extend_lease:
            if not session["fm"].get("files"):
                raise BrainError(
                    f"session {session_id} holds no files, so there is nothing to extend "
                    "(pass --files to lease some first)")
            session["fm"]["lease_expires"] = stamp(minutes=extend_lease)
        stamp_now = now()
        session["fm"]["updated"] = stamp_now
        line = f"- [{stamp_now[11:16]}] "
        line += str(body.get("progress") or "updated")
        if targets:
            line += f" (leased: {', '.join(targets)})"
        session["body"] = coordination._insert_before_outcomes(session["body"], line)
        path = store.update_record("sessions", session, workspace=workspace)
        try:
            stat = path.stat()
        except OSError:
            key = str(path.resolve())
            with _SESSION_RECORD_CACHE_LOCK:
                _SESSION_RECORD_CACHE.pop(key, None)
        else:
            key = str(path.resolve())
            with _SESSION_RECORD_CACHE_LOCK:
                _SESSION_RECORD_CACHE[key] = (
                    stat.st_mtime_ns, stat.st_size, copy.deepcopy(session))
        return {"id": session_id, "workspace": workspace}

    def _session_brief(self, principal, query):
        """Render the small hook envelope without loading the full L0 brief."""
        session_principal = principal.get("kind") == "session"
        workspace = (str(principal.get("workspace") or "") if session_principal else
                     str(query.get("workspace") or ws_mod.default_workspace()))
        seat = (board.resolve_agent(principal.get("seat")) if session_principal else
                board.resolve_agent(board.seat()) or "operator")
        role = (str(principal.get("role") or "") if session_principal else
                board.role_of(seat, workspace))
        task_id = str(principal.get("task_id") or "") if session_principal else ""
        active = coordination.list_sessions(agent=seat, workspace=workspace, active_only=True)
        current = next((item for item in active
                        if not task_id or str(item["fm"].get("task_id") or "") == task_id),
                       None)
        if current and not task_id:
            task_id = str(current["fm"].get("task_id") or "")
        fm = current["fm"] if current else {}
        current_updated = str(fm.get("updated") or "")
        cache_key = (
            "session_brief", str(paths.vault_path().resolve()), role, seat,
            workspace, task_id, current["id"] if current else "", current_updated,
        )
        cached = getattr(self.__class__, "_mc_cache", {}).get(cache_key)
        if cached is not None:
            return cached

        duties = {
            "orchestrator": "Coordinate work and dispatch agents.",
            "planner": "Plan tasks and move cards through planning.",
            "builder": "Implement the assigned task and record findings.",
            "reviewer": "Review work and close approved tasks.",
            "tester": "Verify behavior and record test evidence.",
        }
        raw_files = fm.get("files") or []
        leased_files = (list(raw_files) if isinstance(raw_files, (list, tuple)) else
                        [item.strip() for item in str(raw_files).split(",") if item.strip()])
        names = [_lab(name, 66) for name in leased_files[:3]]
        if len(leased_files) > 3:
            names.append(f"+{len(leased_files) - 3} more")
        leases = ", ".join(names) if names else "none"
        lines = [
            "Second Brain session brief",
            f"Role: {_lab(role or 'operator', 32)} | Seat: {_lab(seat or 'operator', 42)}",
            f"Workspace: {_lab(workspace, 68)} | Task: {_lab(task_id or 'idle', 48)}",
            f"Duty: {_lab(duties.get(role, 'Work within the granted workspace scope.'), 90)}",
            f"Leases ({len(leased_files)}): {_lab(leases, 190)}",
            "READ-ONLY: Use approved tools. Rules: brain://session/ecc.md",
        ]
        brief = "\n".join(lines)
        if len(brief) > 550:
            lines[4] = f"Leases ({len(leased_files)}): see granted session resources"
            brief = "\n".join(lines)
        if not hasattr(self.__class__, "_mc_cache"):
            self.__class__._mc_cache = {}
        self.__class__._mc_cache[cache_key] = brief
        return brief

    def _enforce_session_get(self, path, query, principal):
        if path in ("/api/health", "/api/lock"):
            return True
        if path not in ("/api/session/policy",) and not path.startswith("/api/resources/"):
            role = principal["role"]
            tool = self._session_get_tool(path)
            if tool not in const.ROLE_TOOL_ALLOWLIST.get(role, frozenset()):
                self._error(BrainError(f"role {role} cannot read {path}"), status=403)
                return False
        if (_flag(query.get("all")) or _flag(query.get("all_workspaces"))):
            self._error(BrainError("session grants cannot read all workspaces"), status=403)
            return False
        workspace = str(query.get("workspace") or "").strip()
        bound_workspace = principal["workspace"]
        if workspace and workspace != bound_workspace:
            self._error(BrainError("session grant is bound to another workspace"), status=403)
            return False
        query["workspace"] = bound_workspace

        bound_seat = board.resolve_agent(principal["seat"])
        requested_agent = str(query.get("agent") or "").strip()
        if requested_agent and board.resolve_agent(requested_agent) != bound_seat:
            self._error(BrainError("session grant is bound to another seat"), status=403)
            return False
        if path in ("/agent/bootstrap", "/api/whoami", "/api/next", "/api/route"):
            query["agent"] = bound_seat
        return True

    def _enforce_session_post(self, path, body, query, principal):
        role = principal["role"]
        tool = self._session_post_tool(path)
        if tool not in const.ROLE_TOOL_ALLOWLIST.get(role, frozenset()):
            self._error(BrainError(f"role {role} cannot write {path}"), status=403)
            return False

        if any(_flag(source.get(key)) for source in (body, query)
               for key in ("all", "all_workspaces")):
            self._error(BrainError("session grants cannot write all workspaces"), status=403)
            return False
        bound_workspace = principal["workspace"]
        for source in (body, query):
            requested = str(source.get("workspace") or "").strip()
            if requested and requested != bound_workspace:
                self._error(BrainError("session grant is bound to another workspace"), status=403)
                return False
            source["workspace"] = bound_workspace

        bound_seat = board.resolve_agent(principal["seat"])
        agent_routes = (path in ("/api/notes", "/api/sessions",
                                 "/api/deliberation/post", "/api/squad/claim"))
        field = "agent" if agent_routes else (
            "by" if path.startswith("/api/claims/") and path.endswith("/dispute") else "")
        if field:
            requested = str(body.get(field) or "").strip()
            if requested and board.resolve_agent(requested) != bound_seat:
                self._error(BrainError(f"session grant is bound to seat {bound_seat}"), status=403)
                return False
            body[field] = bound_seat

        if path.startswith("/api/tasks/") and path.endswith("/move"):
            target_status = str(body.get("status") or "")
            if role not in const.TASK_MOVE_ROLE_RULES.get(target_status, frozenset()):
                self._error(BrainError(f"role {role} cannot move a task to {target_status}"), status=403)
                return False
            if _flag(body.get("force")) and role != "orchestrator":
                self._error(BrainError("force task moves require orchestrator role"), status=403)
                return False
            target_agent = str(body.get("agent") or "").strip()
            if (role not in ("orchestrator", "planner") and target_agent
                    and board.resolve_agent(target_agent) != bound_seat):
                self._error(BrainError("role cannot reassign a task to another seat"), status=403)
                return False

        if (path.startswith("/api/sessions/")
                and path.endswith(("/update", "/reserve", "/end"))
                and role != "orchestrator"):
            session_id = path.split("/")[3]
            found = self._session_record(session_id, bound_workspace)
            if not found or board.resolve_agent(found["fm"].get("agent")) != bound_seat:
                self._error(BrainError("session grant does not own this session"), status=403)
                return False
        return True

    # ---- GET ----

    def do_GET(self):
        path = urlparse(self.path).path
        query = self._query()
        if path == "/mcp":
            if self._mcp_bearer_authorized() is None:
                return
            return self._mcp_response(
                405, {"error": "Method Not Allowed"},
                {"Allow": "POST, DELETE, OPTIONS"})
        principal, auth_err = self._resolve_bearer_principal()
        if auth_err is not None:
            return self._error(BrainError(auth_err), status=401)
        if path == "/api/session/brief":
            if principal is None:
                return self._error(BrainError("bearer token required"), status=401)
            if principal["kind"] == "session" and not self._enforce_session_get(
                    path, query, principal):
                return
            brief_format = str(query.get("format") or "plain").strip().lower()
            if brief_format not in ("claude", "codex", "antigravity", "plain"):
                return self._error(BrainError(
                    "unknown brief format; choose claude, codex, antigravity, or plain"),
                    status=400)
            brief = self._session_brief(principal, query)
            if brief_format in ("claude", "codex"):
                return self._send({"hookSpecificOutput": {"additionalContext": brief}})
            if brief_format == "antigravity":
                return self._send({"systemMessage": brief})
            return self._send(brief, content_type="text/plain; charset=utf-8")
        if path == "/api/session/policy":
            if principal is None:
                return self._error(BrainError("bearer token required"), status=401)
            if principal["kind"] == "session":
                allowed = set(const.ROLE_TOOL_ALLOWLIST.get(principal["role"], ()))
                if query.get("client") == "mcpfs":
                    allowed -= set(const.MCPFS_BLOCKED_TOOLS)
                return self._send({**principal, "allowed_tools": sorted(allowed)})
            return self._send({"kind": "operator", "grant_id": None, "seat": None,
                               "role": None, "workspace": None, "task_id": None,
                               "allowed_tools": None})
        if path.startswith("/api/resources/"):
            if principal is None:
                return self._error(BrainError("bearer token required"), status=401)
            if principal["kind"] == "session" and not self._enforce_session_get(
                    path, query, principal):
                return
            try:
                rel = unquote(path[len("/api/resources/"):])
                payload = self._resource_payload(rel, principal, query)
                resource = next((item for item in const.MCP_FIXED_RESOURCES
                                 if item[0] == "brain://" + rel), None)
                if resource is None:
                    raise NotFound(f"resource {rel} not found")
                return self._send(payload, content_type=resource[1] + "; charset=utf-8")
            except NotFound as exc:
                return self._error(exc, 404)
            except BrainError as exc:
                return self._error(exc, 400)
            except Exception as exc:
                return self._error(exc, 500)
        if principal is not None and principal["kind"] == "session":
            if not self._enforce_session_get(path, query, principal):
                return
        try:
            if path == "/api/health":
                return self._send({"ok": True, "vault": str(paths.vault_path()), "time": now()})
            if path == "/api/session":
                # Loopback handshake for the served dashboard: the browser picks
                # up its mutation credential here (or from the served index.html).
                body = json.dumps({"session": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self._set_session_cookie()
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/lock":
                return self._send(lock_status())
            if path == "/agent/bootstrap":
                return self._send(
                    agents.bootstrap_brief(agent=query.get("agent", ""),
                                           workspace=query.get("workspace", "")),
                    content_type="text/plain; charset=utf-8")
            if path == "/api/brief":
                return self._send(l0.read(query.get("workspace", "")),
                                  content_type="text/plain; charset=utf-8")
            if path == "/api/workspaces":
                return self._send(self._workspaces())
            if path == "/api/status":
                return self._send(self._status())
            if path == "/api/runs":
                return self._send(dispatch.all_run_records(self._workspace(query)))
            if path == "/api/breaker":
                self._require_scope(query)
                from . import breaker
                slug = self._workspace(query)
                data = breaker.load_breaker(slug, store.config()).snapshot()
                data["workspace"] = slug
                return self._send(data)
            if path == "/api/integrations":
                from . import broker, sealed_secrets
                return self._send({
                    "integrations": broker.list_integrations(),
                    "secrets": sealed_secrets.list_secrets(),
                })
            if path == "/api/tasks":
                self._require_scope(query)
                return self._send(self._tasks(query))
            if path == "/api/agents":
                self._require_scope(query)
                return self._send(self._agents(query))
            if path == "/api/specs":
                self._require_scope(query)
                return self._send(self._specs(query))
            if path == "/api/goals":
                self._require_scope(query)
                return self._send(self._goals(query))
            if path == "/api/claims":
                self._require_scope(query)
                return self._send(self._claims(query))
            if path == "/api/recall":
                self._require_scope(query)
                return self._send(self._recall(query))
            if path == "/api/graph":
                self._require_scope(query)
                return self._send(self._graph(query))
            if path == "/api/graph/neighbors":
                self._require_scope(query)
                return self._send(self._graph_neighbors(query))
            if path == "/api/leases":
                return self._send(self._leases(query))
            if path == "/api/handoffs":
                return self._send(self._handoffs(query))
            if path == "/api/context":
                self._require_scope(query)
                return self._send(self._context(query))
            if path == "/api/notes":
                self._require_scope(query)
                return self._send(self._notes(query))
            if path == "/api/squad":
                self._require_scope(query)
                return self._send(squad.squad_status(self._workspace(query)))
            if path in ("/api/seats", "/api/seat"):
                self._require_scope(query)
                return self._send(seats.list_seats(self._workspace(query)))
            if path == "/api/deliberation":
                task_id = query.get("task") or query.get("task_id", "")
                slug = self._workspace(query)
                if not task_id:
                    ddir = deliberation.deliberation_dir(slug)
                    rooms = []
                    if ddir.is_dir():
                        for d in ddir.iterdir():
                            if d.is_dir():
                                try:
                                    room = deliberation.get_room(d.name, slug)
                                    ctx = room.get("context", {})
                                    dec = room.get("decision", {})
                                    rooms.append({
                                        "task_id": d.name,
                                        "title": ctx.get("title", ""),
                                        "status": ctx.get("status", "OPEN"),
                                        "decision_status": dec.get("status") if dec else None,
                                        "rounds": ctx.get("current_round", 1),
                                        "participants": ctx.get("required_participants", []),
                                        "created_at": ctx.get("created_at", ""),
                                    })
                                except Exception:
                                    rooms.append({"task_id": d.name})
                    rooms.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
                    return self._send({"rooms": rooms, "workspace": slug, "provenance": "canonical_engine"})
                return self._send(deliberation.get_room(task_id, slug))
            if path == "/api/logs":
                return self._send(self._logs(query))
            if path == "/api/sessions":
                self._require_scope(query)
                return self._send(self._sessions(query))
            if path == "/api/check-files":
                return self._send(self._check_files(query))
            if path == "/api/whoami":
                return self._send(self._whoami(query))
            if path == "/api/doctor":
                return self._send(self._doctor())
            if path == "/api/next":
                self._require_scope(query)
                return self._send(board.next_action(
                    query.get("agent", ""), workspace=query.get("workspace", ""),
                    project=query.get("project", "")))
            if path == "/api/route":
                self._require_scope(query)
                return self._send(board.route(
                    query.get("agent", ""), query.get("prompt", ""),
                    workspace=query.get("workspace", ""),
                    project=query.get("project", "")))
            if path == "/api/models":
                return self._send(self._models(query))
            if path == "/api/verify":
                return self._send(self._verify(query))
            if path == "/api/related":
                self._require_scope(query)
                return self._send(knowledge.related(
                    query.get("claim_id", ""), workspace=query.get("workspace", "")))
            if path in ("/api/mission-control/state", "/api/mission-control/projection"):
                self._require_scope(query)
                return self._send(self._mission_control_state(query))
            if path == "/api/mission-control/capabilities":
                return self._send(self._mission_control_capabilities(query))
            if path == "/api/mission-control/agents":
                self._require_scope(query)
                return self._send(self._mission_control_agents(query))
            if path == "/api/workspace/cockpit":
                self._require_scope(query)
                return self._send(self._workspace_cockpit(query))
            if path == "/api/workspace/diff":
                self._require_scope(query)
                return self._send(self._workspace_diff(query))
            if path == "/api/workspace/export":
                self._require_scope(query)
                return self._send(self._workspace_export(query))
            if path in ("/api/events/stream", "/api/mission-control/stream"):
                self._require_scope(query)
                return self._events_stream(query)
            if path == "/api/logs/stream":
                self._require_scope(query)
                return self._logs_stream(query)
        except NotFound as exc:
            return self._error(exc, 404)
        except BrainError as exc:
            return self._error(exc, 409 if isinstance(exc, (LeaseConflict, ReviewGate, CycleDetectedError, DeliberationGate)) else 400)
        except Exception as exc:  # never take the dashboard down
            return self._error(exc, 500)

        if path.startswith("/api/"):
            return self._send({"error": f"unknown endpoint {path}"}, status=404)
        return self._static(path)

    # ---- payload builders ----

    def _workspaces(self):
        return [ws_mod.describe(explicit=slug) for slug in ws_mod.all_slugs()]

    def _workspaces_write(self, body):
        action = body.get("action", "")
        name = body.get("name", "")
        path = body.get("path", "")
        if action == "add":
            if not name:
                raise BrainError("workspace name required")
            slug = ws_mod.register(name, path=path,
                                   description=body.get("description", ""),
                                   make_default=bool(body.get("default")))
            actions = ws_mod.bind_directory(slug, path) if path else []
            return {"slug": slug, "actions": actions}
        if action == "bind":
            slug = ws_mod.resolve_alias(name) if name else ws_mod.detect(path)
            actions = ws_mod.bind_directory(slug, path)
            return {"slug": slug, "actions": actions}
        if action == "remove":
            if not name:
                raise BrainError("workspace name required")
            return {"removed": ws_mod.unregister(name)}
        raise BrainError(f"unknown workspaces action {action!r}")

    def _status(self):
        # Reads only: atomic writes mean no lock is needed, and holding one here
        # would serialise the whole dashboard behind a single slow request.
        stats = knowledge.stats()
        unreviewed = len(knowledge.unreviewed())
        tasks = board.list_tasks(all_workspaces=True)
        sessions = coordination.list_sessions(all_workspaces=True, active_only=True)
        locks = store.build_locks()
        dstatus = daemon.daemon_status()
        budget = l0.budget_state()
        return {
            "status": "healthy",
            "vault": str(paths.vault_path()),
            "version": __import__("brain").__version__,
            "workspaces": ws_mod.all_slugs(),
            "default_workspace": ws_mod.default_workspace(),
            "claims_total": stats["total"],
            "claims_active": stats["by_status"].get("active", 0),
            "unreviewed_claims": unreviewed,
            "claims_by_status": stats["by_status"],
            "claims_by_workspace": stats["by_workspace"],
            "tasks_total": len(tasks),
            "tasks_active": len([t for t in tasks
                                 if t["fm"].get("status") in ("planning", "running", "review")]),
            "specs_total": len(board.list_specs(all_workspaces=True)),
            "sessions_active": len(sessions),
            "file_locks": len(locks),
            "l0_bytes": budget["bytes"],
            "l0_budget": budget["budget"],
            "daemon": dstatus,
            "daemon_active": dstatus["active"],
            "index": {"engine": "sqlite_fts5", "bm25": True},
        }

    def _tasks(self, query):
        slug = query.get("workspace", "")
        tasks = board.list_tasks(workspace=slug, project=query.get("project", ""),
                                 status=query.get("status", ""),
                                 all_workspaces=self._all_workspaces(query))
        runs = {r.get("task_id"): r for r in dispatch.all_run_records(slug)}
        out = []
        for task in tasks:
            fm = task["fm"]
            meta = board.agent_meta(fm.get("agent"))
            tags = []
            if fm.get("project") and str(fm["project"]) not in tags:
                tags.append(str(fm["project"]))
            if fm.get("workspace") and str(fm["workspace"]) not in tags:
                tags.append(str(fm["workspace"]))
            if fm.get("tags"):
                raw = fm["tags"]
                for tag in (raw if isinstance(raw, list) else str(raw).split(",")):
                    tag = str(tag).strip()
                    if tag and tag not in tags:
                        tags.append(tag)
            run = runs.get(task["id"]) or {}
            entry = {
                "id": task["id"],
                "title": fm.get("title", "Untitled task"),
                "status": fm.get("status", "backlog"),
                "assignee": meta,
                "tags": tags,
                "specLink": fm.get("spec_id", ""),
                "description": task["body"].strip(),
                "createdAt": fm.get("created", ""),
                "updatedAt": fm.get("updated", ""),
                "workspace": task["workspace"],
                "agent": board.resolve_agent(fm.get("agent")),
                "runState": ("running" if run.get("returncode") is None and run else
                             "finished" if run else "none"),
            }
            if isinstance(fm.get("files"), list) and fm["files"]:
                entry["files"] = fm["files"]
            out.append(entry)
        return out

    def _agents(self, query):
        slug = query.get("workspace", "")
        all_workspaces = self._all_workspaces(query)
        slugs = ws_mod.all_slugs() if all_workspaces else ws_mod.read_scope(
            slug or ws_mod.default_workspace())
        entries = {}

        def ensure(workspace, agent):
            canonical = board.resolve_agent(agent)
            if not canonical or canonical == "unknown":
                return None
            key = (workspace, canonical)
            if key not in entries:
                meta = board.agent_meta(canonical)
                entries[key] = {
                    "id": canonical,
                    "name": meta["name"],
                    "code": meta["code"],
                    "color": meta["color"],
                    "workspace": workspace,
                    "status": "idle",
                    "currentTask": None,
                    "tasks": [],
                    "leases": [],
                    "unreadCount": 0,
                    "lastEventAt": "",
                    "sessions": [],
                    "messages": [],
                    "_activeSessions": [],
                }
            return entries[key]

        tasks = board.list_tasks(workspace=slug, all_workspaces=all_workspaces)
        for task in tasks:
            fm = task["fm"]
            entry = ensure(task["workspace"], fm.get("agent"))
            if entry is None:
                continue
            entry["tasks"].append({
                "id": task["id"],
                "title": fm.get("title", "Untitled task"),
                "status": fm.get("status", "backlog"),
                "updatedAt": fm.get("updated", ""),
            })
            entry["lastEventAt"] = max(entry["lastEventAt"], str(fm.get("updated") or ""))

        sessions = coordination.list_sessions(workspace=slug, all_workspaces=all_workspaces)
        for session in sessions:
            fm = session["fm"]
            entry = ensure(session["workspace"], fm.get("agent"))
            if entry is None:
                continue
            summary = {
                "id": session["id"],
                "status": fm.get("status", ""),
                "task": fm.get("task", ""),
                "taskId": fm.get("task_id", ""),
                "started": fm.get("started", ""),
                "updated": fm.get("updated", ""),
                "ended": fm.get("ended", ""),
            }
            entry["sessions"].append(summary)
            if fm.get("status") == coordination.ACTIVE:
                entry["_activeSessions"].append(summary)
            entry["lastEventAt"] = max(
                entry["lastEventAt"], str(fm.get("updated") or fm.get("started") or ""))

        for workspace in slugs:
            messages_root = ws_mod.workspace_dir(workspace) / messaging.MESSAGES_DIR
            if not messages_root.is_dir():
                continue
            for inbox in messages_root.glob("inbox-*"):
                if not inbox.is_dir():
                    continue
                agent = inbox.name[len("inbox-"):]
                msg_files = sorted(inbox.glob("msg-*.md"), reverse=True)
                if not msg_files:
                    continue
                entry = ensure(workspace, agent)
                if entry is None:
                    continue
                unread = 0
                from .frontmatter import parse as fm_parse
                for i, path in enumerate(msg_files):
                    try:
                        text = path.read_text(encoding="utf-8", errors="replace")
                        if i < 6:
                            fm, body = fm_parse(text)
                            is_unread = not fm.get("read", False)
                            if is_unread:
                                unread += 1
                            entry["messages"].append({
                                "id": fm.get("id", path.stem),
                                "from": fm.get("from", ""),
                                "kind": fm.get("kind", "message"),
                                "taskId": fm.get("task_id", ""),
                                "read": not is_unread,
                                "created": fm.get("created", ""),
                                "body": body.strip(),
                            })
                            if fm.get("created"):
                                entry["lastEventAt"] = max(entry["lastEventAt"], str(fm["created"]))
                        else:
                            if "read: true" not in text[:250]:
                                unread += 1
                    except Exception:
                        pass
                entry["unreadCount"] = unread

        for target, info in store.build_locks().items():
            if info["workspace"] not in slugs:
                continue
            entry = ensure(info["workspace"], info.get("agent"))
            if entry is not None:
                entry["leases"].append(target)

        recent_events = events.read_events(workspace=slug, all_workspaces=all_workspaces,
                                           reverse=True, limit=300)
        for event in recent_events:
            actor = str(event.get("actor") or "")
            if not actor.startswith("agent:"):
                continue
            entry = ensure(event.get("workspace") or slug, actor[len("agent:"):])
            if entry is not None:
                entry["lastEventAt"] = max(entry["lastEventAt"],
                                           str(event.get("timestamp") or ""))

        task_priority = {"running": 0, "blocked": 1, "review": 2, "coordinating": 3,
                         "planning": 4, "ready": 5, "backlog": 6}
        result = []
        now_utc = datetime.now(timezone.utc)
        for entry in entries.values():
            entry["tasks"].sort(key=lambda task: task["updatedAt"], reverse=True)
            entry["sessions"].sort(key=lambda session: session["started"], reverse=True)
            entry["messages"].sort(key=lambda message: message["created"], reverse=True)
            entry["leases"].sort()
            active_sessions = entry.pop("_activeSessions")
            tasks_by_id = {task["id"]: task for task in entry["tasks"]}
            for session in active_sessions:
                if session["taskId"] in tasks_by_id:
                    entry["currentTask"] = tasks_by_id[session["taskId"]]
                    break
                if session["taskId"] or session["task"]:
                    entry["currentTask"] = {
                        "id": session["taskId"],
                        "title": session["task"] or session["taskId"],
                        "status": "running",
                        "updatedAt": session["updated"],
                    }
                    break
            if entry["currentTask"] is None:
                candidates = [task for task in entry["tasks"] if task["status"] != "done"]
                candidates.sort(key=lambda task: (
                    task_priority.get(task["status"], 10), task["updatedAt"]))
                if candidates:
                    entry["currentTask"] = candidates[0]

            task_states = {task["status"] for task in entry["tasks"]}
            last_event = parse_ts(entry["lastEventAt"])
            is_stale = (last_event is None or
                        (now_utc - last_event).total_seconds() > 86400)

            # Check if any review/blocked tasks were actually updated recently (within 7 days)
            recent_task_states = set()
            for task in entry["tasks"]:
                t_up = parse_ts(task.get("updatedAt"))
                if t_up and (now_utc - t_up).total_seconds() <= 7 * 86400:
                    recent_task_states.add(task["status"])

            if active_sessions:
                entry["status"] = "running"
            elif "blocked" in recent_task_states:
                entry["status"] = "blocked"
            elif "review" in recent_task_states:
                entry["status"] = "review"
            elif is_stale:
                entry["status"] = "stale"
            elif "blocked" in task_states or "review" in task_states:
                entry["status"] = "stale"
            entry["sessions"] = entry["sessions"][:6]
            entry["messages"] = entry["messages"][:6]
            result.append(entry)

        status_priority = {"running": 0, "blocked": 1, "review": 2, "idle": 3, "stale": 4}
        return sorted(result, key=lambda entry: (
            status_priority.get(entry["status"], 5), entry["workspace"], entry["id"]))

    def _specs(self, query):
        specs = board.list_specs(workspace=query.get("workspace", ""),
                                 project=query.get("project", ""),
                                 all_workspaces=self._all_workspaces(query))
        return [{
            "id": spec["id"],
            "title": spec["fm"].get("title", ""),
            "project": spec["fm"].get("project", ""),
            "workspace": spec["workspace"],
            "phases": (spec["fm"].get("phases") or []) if isinstance(
                spec["fm"].get("phases"), list) else [
                p.strip() for p in str(spec["fm"].get("phases") or "").split(",") if p.strip()],
            "created": spec["fm"].get("created", ""),
            "body": spec["body"],
        } for spec in specs]

    def _goals(self, query):
        specs = self._specs(query)
        return {"goals": specs, "count": len(specs)}

    def _claims(self, query):
        if _flag(query.get("semantic")) or _flag(query.get("graph")):
            res = self._recall(query)
            return {"claims": res["matches"], "withheld": res.get("withheld", []), "count": len(res["matches"])}
        shown, withheld = knowledge.recall(
            query=query.get("q", ""), workspace=query.get("workspace", ""),
            tag=query.get("tag", ""), status=query.get("status", ""),
            include_withheld=str(query.get("withheld", "")).lower() in ("1", "true"),
            all_workspaces=self._all_workspaces(query),
            limit=_clamp_int(query.get("limit"), default=0, min_val=0, max_val=50),
        )
        return {"claims": shown, "withheld": withheld, "count": len(shown) + len(withheld)}

    def _resource_payload(self, rel, principal, query):
        """Render one of the fixed, read-only MCP resource URIs."""
        if not any(uri == "brain://" + rel for uri, *_ in const.MCP_FIXED_RESOURCES):
            raise NotFound(f"resource {rel} not found")
        session_principal = principal.get("kind") == "session"
        seat = (board.resolve_agent(principal.get("seat")) if session_principal
                else board.resolve_agent(board.seat()) or "operator")
        workspace = (str(principal.get("workspace") or "") if session_principal
                     else str(query.get("workspace") or ws_mod.default_workspace()))
        role = (str(principal.get("role") or "") if session_principal
                else board.role_of(seat, workspace))
        task_id = str(principal.get("task_id") or "") if session_principal else ""
        allowed = sorted(const.ROLE_TOOL_ALLOWLIST.get(role, ())) if session_principal else None

        active = [item for item in coordination.list_sessions(
            agent=seat, workspace=workspace, active_only=True)
            if not task_id or str(item["fm"].get("task_id") or "") == task_id]
        current = active[0] if active else None
        if current is not None and not task_id:
            task_id = str(current["fm"].get("task_id") or "")
        fm = current["fm"] if current else {}
        raw_files = fm.get("files") or []
        leased_files = (list(raw_files) if isinstance(raw_files, (list, tuple)) else
                        [item.strip() for item in str(raw_files).split(",") if item.strip()])

        task_found = board.get_task(task_id, workspace) if task_id else None
        task_record = task_found[1] if task_found else None
        spec_id = str(task_record["fm"].get("spec_id") or "") if task_record else ""
        spec_found = board.get_spec(spec_id, workspace) if spec_id else None
        cacheable = rel in {
            "session/BRIEF.md", "session/whoami.json", "session/work/task.md",
            "session/work/spec.md", "session/work/leases.txt",
            "session/work/scratchpad.md", "workspace/board.md",
            "workspace/claims.jsonl", "session/ecc.md",
        }
        cache_key = (
            "mcp_res", str(paths.vault_path().resolve()), rel, workspace, seat, role,
            task_id, current["id"] if current else "",
            (str(fm.get("updated") or ""),
             str(task_record["fm"].get("updated") or "") if task_record else "",
             str(spec_found[1]["fm"].get("updated") or "") if spec_found else ""),
        )
        if cacheable:
            cached = getattr(self.__class__, "_mc_cache", {}).get(cache_key)
            if cached is not None:
                return cached

        def cache_result(payload):
            if cacheable:
                if not hasattr(self.__class__, "_mc_cache"):
                    self.__class__._mc_cache = {}
                self.__class__._mc_cache[cache_key] = payload
            return payload

        if rel == "session/BRIEF.md":
            duties = {
                "orchestrator": "Coordinate work, dispatch agents, and maintain the board.",
                "planner": "Plan tasks, assign work, and move cards through planning.",
                "builder": "Implement the assigned task and record durable findings.",
                "reviewer": "Review claims and completed work; close approved tasks.",
                "tester": "Verify behavior and record test evidence.",
            }
            tools = ", ".join(allowed or ()) if allowed is not None else "operator access"
            return cache_result(("# READ-ONLY SESSION BRIEF\n\n"
                    "This resource is read-only. Use the approved tools for changes.\n\n"
                    f"- Seat: `{seat or 'operator'}`\n- Role: `{role}`\n"
                    f"- Workspace: `{workspace}`\n- Task: `{task_id or '(idle)'}`\n"
                    f"- Duty: {duties.get(role, 'Operate within the granted workspace scope.')}\n"
                    f"- Allowed tools: {tools}\n"
                    f"- ECC: brain://session/ecc.md\n\n## Workspace brief\n\n"
                    f"{l0.read(workspace)}"))
        if rel == "session/ecc.md":
            return cache_result(ecc.role_markdown(role))
        if rel == "session/whoami.json":
            return cache_result({
                "kind": principal.get("kind"),
                "grant_id": principal.get("grant_id"),
                "seat": seat,
                "role": role,
                "workspace": workspace,
                "task_id": task_id,
                "session_id": current["id"] if current else None,
                "worktree": str(fm.get("worktree") or ""),
                "leased_files": leased_files,
            })
        if rel == "session/work/task.md":
            if not task_record:
                return cache_result("# No active task\n\nThis session has no linked task card.\n")
            return cache_result(task_record["body"].strip() + "\n")
        if rel == "session/work/spec.md":
            if not spec_found:
                return cache_result("# No linked specification\n\nThe active task has no available upstream spec.\n")
            return cache_result(spec_found[1]["body"].strip() + "\n")
        if rel == "session/work/leases.txt":
            return cache_result("\n".join(leased_files) + ("\n" if leased_files else ""))
        if rel == "session/work/scratchpad.md":
            notes = coordination.read_notes(workspace=workspace, limit=20)
            lines = ["# READ-ONLY WORKSPACE SCRATCHPAD", "",
                     "Recent workspace notes (read-only):", ""]
            if notes:
                for note in notes:
                    lines.extend([f"## {note.get('created', '')} · {note.get('agent', 'unknown')}",
                                  "", str(note.get("body") or "").strip(), ""])
            else:
                lines.append("No recent notes.")
            return cache_result("\n".join(lines).rstrip() + "\n")
        if rel == "workspace/board.md":
            tasks = board.list_tasks(workspace=workspace)
            groups = {status: [] for status in const.TASK_STATUSES}
            for item in tasks:
                status = str(item["fm"].get("status") or "backlog")
                groups.setdefault(status, []).append(item)
            lines = [f"# Workspace board: {workspace}", ""]
            for status in const.TASK_STATUSES:
                lines.extend([f"## {status}", ""])
                for item in groups.get(status, []):
                    lines.append(f"- **{item['id']}** — {item['fm'].get('title', 'Untitled task')} "
                                 f"(`{item['fm'].get('agent') or 'unassigned'}`)")
                if not groups.get(status):
                    lines.append("- (empty)")
                lines.append("")
            return cache_result("\n".join(lines).rstrip() + "\n")
        if rel == "workspace/claims.jsonl":
            claims = self._claims({"workspace": workspace}).get("claims", [])[:500]
            return cache_result("\n".join(json.dumps(item, ensure_ascii=False) for item in claims) + (
                "\n" if claims else "")
            )
        raise NotFound(f"resource {rel} not found")

    def _recall(self, query):
        semantic = _flag(query.get("semantic"))
        graph = _flag(query.get("graph"))
        limit = _clamp_int(query.get("limit"), default=10, min_val=1, max_val=50)
        status = query.get("status", "active") or "active"
        tag = query.get("tag", "")
        maturity = query.get("maturity", "")
        slug = query.get("workspace", "")
        all_ws = self._all_workspaces(query)

        if semantic or graph:
            from . import rag, workspaces as ws_mod
            scope = ws_mod.all_slugs() if all_ws else ws_mod.read_scope(slug or ws_mod.default_workspace())
            filters = {"status": status}
            if tag:
                filters["tags"] = tag
            if maturity:
                filters["maturity"] = maturity

            max_n = _clamp_int(query.get("max_neighbors"), default=2, min_val=1, max_val=5)
            raw_matches = rag.hybrid_search(
                kind="claims",
                query=query.get("q", ""),
                workspace=scope,
                limit=limit,
                filters=filters,
                with_graph=graph,
                max_graph_neighbors=max_n,
            )
            matches = []
            for row in raw_matches:
                entry = {
                    "id": row["id"],
                    "workspace": row.get("workspace", ""),
                    "claim": row.get("claim", ""),
                    "status": row.get("status") or "active",
                    "confidence": row.get("confidence") or "",
                    "maturity": row.get("maturity") or "provisional",
                    "source": row.get("source", ""),
                    "tags": row.get("tags", ""),
                }
                if "score" in row:
                    entry["score"] = row["score"]
                if "graph_hop" in row:
                    entry["graph_hop"] = row["graph_hop"]
                    entry["graph_parent"] = row.get("graph_parent", "")
                matches.append(entry)
            return {"matches": matches, "withheld": []}
        else:
            shown, withheld = knowledge.recall(
                query=query.get("q", ""), workspace=slug,
                tag=tag, status=status,
                all_workspaces=all_ws, limit=limit,
            )
            return {"matches": shown, "withheld": withheld}

    def _graph_neighbors(self, query):
        claim_id = (query.get("id") or query.get("claim_id") or "").strip()
        if not claim_id:
            return {"error": "Missing required parameter 'id'", "neighbors": []}

        from . import rag, store, workspaces as ws_mod
        slug = query.get("workspace", "") or ws_mod.default_workspace()
        rec = store.read_record("claims", claim_id, slug)
        if not rec and slug != "global":
            rec = store.read_record("claims", claim_id, "global")

        body = ""
        fm = {}
        target_ws = slug
        if rec:
            body = rec.get("body", "")
            fm = rec.get("fm", {})
            target_ws = rec.get("workspace", slug)
        else:
            conn = rag._connect()
            try:
                table_name = index._table("claims") if hasattr(index, "_table") else "claims_fts"
                row = conn.execute(f"SELECT body, workspace FROM {table_name} WHERE id = ?", (claim_id,)).fetchone()
                if row:
                    body = row[0] or ""
                    target_ws = row[1] or slug
            except Exception:
                pass
            finally:
                conn.close()

        if not body and not fm:
            return {"id": claim_id, "neighbors": [], "count": 0}

        candidate = {
            "id": claim_id,
            "fm": fm,
            "body": body,
            "score": 1.0,
        }
        all_ws = self._all_workspaces(query)
        scope = ws_mod.all_slugs() if all_ws else ws_mod.read_scope(slug)
        max_n = _clamp_int(query.get("max_neighbors"), default=2, min_val=1, max_val=5)

        raw_neighbors = rag.expand_graph_neighbors(
            candidates=[candidate],
            workspaces=scope,
            max_neighbors=max_n,
        )
        neighbors = []
        for n in raw_neighbors:
            entry = {
                "id": n["id"],
                "workspace": n.get("workspace", ""),
                "claim": n.get("claim", ""),
                "status": n.get("status") or "active",
                "confidence": n.get("confidence") or "",
                "maturity": n.get("maturity") or "provisional",
                "source": n.get("source", ""),
                "tags": n.get("tags", ""),
                "score": n.get("score", 0.0),
                "graph_hop": n.get("graph_hop", 1),
                "graph_parent": n.get("graph_parent", claim_id),
            }
            neighbors.append(entry)

        return {
            "id": claim_id,
            "workspace": rec.get("workspace", slug),
            "neighbors": neighbors,
            "count": len(neighbors),
        }

    def _graph(self, query):
        slug = query.get("workspace", "")
        nodes = []
        specs = board.list_specs(workspace=slug, all_workspaces=self._all_workspaces(query))
        tasks = board.list_tasks(workspace=slug, all_workspaces=self._all_workspaces(query))
        specs_by_id = {s["id"]: s for s in specs}
        for i, spec in enumerate(specs):
            nodes.append({"id": spec["id"], "label": _lab(spec["fm"].get("title")),
                          "type": "spec", "x": 60 + i * 260, "y": 60,
                          "status": "in_progress", "connections": [],
                          "meta": {"project": spec["fm"].get("project", ""),
                                   "workspace": spec["workspace"]}})
        for i, task in enumerate(tasks):
            links = []
            spec_id = task["fm"].get("spec_id")
            if spec_id and spec_id in specs_by_id:
                links.append(spec_id)
                for node in nodes:
                    if node["id"] == spec_id:
                        node["connections"].append(task["id"])
            nodes.append({
                "id": task["id"], "label": _lab(task["fm"].get("title")), "type": "task",
                "x": 60 + (i % 6) * 220, "y": 220 + (i // 6) * 130,
                "status": {"done": "complete", "review": "in_progress",
                           "running": "in_progress"}.get(task["fm"].get("status"), "pending"),
                "connections": links,
                "meta": {"agent": str(task["fm"].get("agent") or ""),
                         "workspace": task["workspace"]},
            })
        claims, _ = knowledge.recall(workspace=slug, all_workspaces=self._all_workspaces(query),
                                     limit=24)
        for i, claim in enumerate(claims):
            nodes.append({
                "id": claim["id"], "label": _lab(claim["claim"]), "type": "claim",
                "x": 60 + (i % 6) * 220, "y": 560 + (i // 6) * 110,
                "status": "complete", "connections": [],
                "meta": {"workspace": claim["workspace"], "source": claim["source"],
                         "confidence": str(claim["confidence"])},
            })
        return nodes

    def _leases(self, query):
        leases = []
        for target, info in store.build_locks().items():
            meta = board.agent_meta(info["agent"])
            leases.append({
                "id": f"lease-{info['session_id']}-{abs(hash(target)) % 10000}",
                "file": target,
                "holder": meta["name"],
                "holderCode": meta["code"],
                "holderColor": meta["color"],
                "workspace": info["workspace"],
                "duration": f"{info['remaining_mins']}m remaining",
            })
        return leases

    def _handoffs(self, query):
        out = []
        for session in coordination.handoffs(workspace=query.get("workspace", ""), limit=10):
            fm = session["fm"]
            source = board.agent_meta(fm.get("agent"))
            target = board.agent_meta(fm.get("target_agent"))
            ended = str(fm.get("ended") or "")
            out.append({
                "id": f"h-{session['id']}",
                "from": source["name"], "fromCode": source["code"],
                "to": target["name"], "toCode": target["code"],
                "task_id": fm.get("task_id", ""),
                "workspace": session["workspace"],
                "testStatus": fm.get("test_status", ""),
                "timeAgo": _human(ended) if ended else "in progress",
            })
        return out

    def _context(self, query):
        out = []
        for note in coordination.read_notes(workspace=query.get("workspace", ""),
                                            limit=_int(query.get("limit"), 25),
                                            all_workspaces=self._all_workspaces(query)):
            meta = board.agent_meta(note.get("agent"))
            out.append({"id": note["id"], "source": meta["name"], "color": meta["color"],
                        "text": (note.get("body") or "").strip(),
                        "workspace": note.get("workspace", ""),
                        "project": note.get("project", ""),
                        "timestamp": _human(note.get("created"))})
        return out

    def _notes(self, query):
        notes = coordination.read_notes(
            query=query.get("q", ""),
            workspace=self._workspace(query),
            project=query.get("project", ""),
            agent=query.get("agent", ""),
            topic=query.get("topic", ""),
            limit=_int(query.get("limit"), 50),
            all_workspaces=self._all_workspaces(query),
        )
        out = []
        for note in notes:
            meta = board.agent_meta(note.get("agent"))
            out.append({
                "id": note["id"],
                "source": meta["name"],
                "agent": note.get("agent", ""),
                "color": meta["color"],
                "topic": note.get("topic", ""),
                "text": (note.get("body") or "").strip(),
                "workspace": note.get("workspace", ""),
                "project": note.get("project", ""),
                "created": note.get("created", ""),
                "timestamp": _human(note.get("created")),
            })
        return out

    def _logs(self, query):
        entries = []
        slugs = [query["workspace"]] if query.get("workspace") else ws_mod.all_slugs()
        for slug in slugs:
            directory = dispatch.run_dir(slug)
            if not directory.is_dir():
                continue
            files = sorted(directory.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
            for path in files[:4]:
                try:
                    stat = path.stat()
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                stamp = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc) \
                    .strftime("%H:%M:%S")
                for line in text.splitlines()[-const.MAX_DISPATCH_LOG_LINES:]:
                    if not line.strip():
                        continue
                    upper = line.upper()
                    level = ("ERR" if "ERROR" in upper or "TRACEBACK" in upper else
                             "WARN" if "WARN" in upper else
                             "OK" if "DONE" in upper or "PASSED" in upper else "INFO")
                    entries.append({
                        "id": f"log-{slug}-{path.stem}-{len(entries)}",
                        "timestamp": stamp,
                        "level": level,
                        "tag": f"[{path.stem}]",
                        "sourceColor": board.agent_meta(
                            (dispatch.read_run_record(slug, path.stem) or {}).get("agent"))["color"],
                        "message": line[:200],
                        "workspace": slug,
                    })
        return entries

    def _sessions(self, query):
        rows = coordination.list_sessions(
            agent=query.get("agent", ""), workspace=query.get("workspace", ""),
            project=query.get("project", ""),
            active_only=_flag(query.get("active")),
            all_workspaces=self._all_workspaces(query))
        out = []
        for session in rows:
            fm = session["fm"]
            out.append({
                "id": session["id"],
                "agent": fm.get("agent", ""),
                "status": fm.get("status", ""),
                "task": fm.get("task", ""),
                "task_id": fm.get("task_id", ""),
                "project": fm.get("project", ""),
                "files": fm.get("files"),
                "lease_expires": fm.get("lease_expires", ""),
                "started": fm.get("started", ""),
                "updated": fm.get("updated", ""),
                "ended": fm.get("ended", ""),
                "target_agent": fm.get("target_agent", ""),
                "test_status": fm.get("test_status", ""),
                "workspace": session["workspace"],
                "worktree": str(fm.get("worktree") or ""),
            })
        return out

    def _check_files(self, query):
        files = query.get("files", "")
        conflicts = coordination.check_files(files, workspace=query.get("workspace", ""),
                                             worktree=query.get("worktree", ""))
        return {"ok": not conflicts, "files": files,
                "conflicts": [{"file": target, **info} for target, info in conflicts]}

    def _whoami(self, query):
        agent = board.resolve_agent(query.get("agent", "")) or "operator"
        slug = ws_mod.detect(explicit=query.get("workspace", ""))
        active = [s for s in coordination.list_sessions(workspace=slug, active_only=True)
                  if board.resolve_agent(s["fm"].get("agent")) == agent]
        raw_files = active[0]["fm"].get("files") if active else []
        if isinstance(raw_files, list):
            leases = raw_files
        else:
            leases = [f.strip() for f in str(raw_files).split(",") if f.strip()]
        return {
            "agent": agent,
            "role": board.role_of(agent),
            "workspace": slug,
            "workspace_path": ws_mod.entry(slug).get("path", ""),
            "vault": str(paths.vault_path()),
            "session": active[0]["id"] if active else None,
            "leases": leases,
        }

    def _doctor(self):
        # doctor's check logic lives in the CLI; reuse it verbatim rather than
        # duplicating the checks here.
        import io
        from contextlib import redirect_stdout
        from types import SimpleNamespace
        from .cli import Out, cmd_doctor
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            cmd_doctor(SimpleNamespace(), Out(as_json=True), None)
        return json.loads(buffer.getvalue())

    def _models(self, query):
        from . import models
        action = query.get("action", "") or "list"
        agent = query.get("agent", "")
        if action == "recommend":
            return models.recommend_model(
                agent, prompt=query.get("prompt", ""), role=query.get("role", ""),
                files=[f.strip() for f in (query.get("files", "") or "").split(",")
                       if f.strip()])
        return models.list_all_models(agent)

    def _verify(self, query):
        claim_id = query.get("id", "")
        problems = knowledge.verify(claim_id, deep=True)
        pending = [] if claim_id else knowledge.unreviewed(
            query.get("workspace", ""), all_workspaces=True)
        return {"ok": not problems, "problems": problems,
                "unreviewed": len(pending), "unreviewed_examples": pending[:5]}

    def _mission_control_state(self, query):
        cache_key = (self._workspace(query), self._all_workspaces(query))
        now_time = time.time()
        cached = getattr(self.__class__, "_mc_cache", {}).get(cache_key)
        if cached and (now_time - cached["ts"]) < 4.0:
            return cached["data"]

        from . import evidence, models
        slug = self._workspace(query)
        tasks = board.list_tasks(slug)
        status_map = {t["id"]: str(t.get("fm", {}).get("status", "backlog")) for t in tasks}
        active_sessions = coordination.list_sessions(slug, active_only=True)
        session_by_task = {str(s.get("fm", {}).get("task_id", "")): s for s in active_sessions if s.get("fm", {}).get("task_id")}
        rdir = evidence.receipts_dir(slug or ws_mod.default_workspace())
        receipts_by_task = {}
        if rdir.is_dir():
            for path in rdir.glob("*.json"):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        r = json.load(f)
                    t_id = str(r.get("task_id") or "")
                    if t_id:
                        receipts_by_task.setdefault(t_id, []).append(r)
                except Exception:
                    pass

        runs = {r.get("task_id"): r for r in dispatch.all_run_records(slug)}
        projected_tasks = []
        for t in tasks:
            tid = t["id"]
            fm = t.get("fm", {})
            deps = fm.get("depends_on") or []
            if isinstance(deps, str):
                deps = [d.strip() for d in deps.split(",") if d.strip()]
            dag_state = events.evaluate_dag_node_state(tid, deps, status_map)
            active_s = session_by_task.get(tid)
            leases = active_s.get("fm", {}).get("leases", []) if active_s else []
            lease_owner = active_s.get("fm", {}).get("agent") if active_s else None
            receipts = receipts_by_task.get(tid, [])
            ev_status = "witness_verified" if any(r.get("attested") for r in receipts) else ("bootstrap_verified" if receipts else "unattested")

            meta = board.agent_meta(fm.get("agent"))
            tags = []
            if fm.get("project") and str(fm["project"]) not in tags:
                tags.append(str(fm["project"]))
            if fm.get("workspace") and str(fm["workspace"]) not in tags:
                tags.append(str(fm["workspace"]))
            if fm.get("tags"):
                raw = fm["tags"]
                for tag in (raw if isinstance(raw, list) else str(raw).split(",")):
                    tag = str(tag).strip()
                    if tag and tag not in tags:
                        tags.append(tag)
            run = runs.get(tid) or {}

            projected_tasks.append({
                "id": tid,
                "title": fm.get("title", ""),
                "status": fm.get("status", "backlog"),
                "phase": fm.get("phase", ""),
                "spec_id": fm.get("spec_id", ""),
                "specLink": fm.get("spec_id", ""),
                "agent": fm.get("agent", ""),
                "assignee": meta,
                "tags": tags,
                "description": t.get("body", "").strip(),
                "project": fm.get("project", slug),
                "depends_on": deps,
                "dag_state": dag_state,
                "leases": leases,
                "lease_owner": lease_owner,
                "evidence_status": ev_status,
                "created": str(fm.get("created", "")),
                "createdAt": str(fm.get("created", "")),
                "updated": str(fm.get("updated", "")),
                "updatedAt": str(fm.get("updated", "")),
                "workspace": t.get("workspace", slug),
                "runState": ("running" if run.get("returncode") is None and run else
                             "finished" if run else "none"),
            })

        agent_entries = self._agents(query)
        if not hasattr(self.__class__, "_executor_cache"):
            self.__class__._executor_cache = {}
        for a in agent_entries:
            canonical = a["id"]
            if canonical not in self.__class__._executor_cache:
                adapter = models.get_executor_adapter("local_process", workspace=slug, agent=canonical)
                self.__class__._executor_cache[canonical] = adapter.describe()
            a["executor"] = dict(self.__class__._executor_cache[canonical])

        executors = {
            name: models.get_executor_capabilities(name)
            for name in models.EXECUTOR_CAPABILITY_PROFILES
        }
        ui_capabilities = {
            "supports_diff_inspection": True,
            "supports_streaming_logs": True,
            "supports_filesystem_lease": True,
            "supports_attestation": True,
            "supports_cancellation": True,
            "supports_autonomous_board_pickup": False,
            "supports_drag_to_form_teams": False,
            "supports_speculative_health_bars": False,
            "supports_bearer_only_remote_control": False,
            "supports_unbacked_retry": False,
        }

        dstatus = daemon.daemon_status()
        from . import attest, breaker
        cap = attest.capability()
        tmode = attest.mode()
        active_sessions_data = [dict(s.get("fm", {}), id=s["id"]) for s in active_sessions]
        breaker_state = breaker.load_breaker(slug, store.config()).snapshot()
        breaker_state["workspace"] = slug

        state_dict = {
            "provenance": "canonical_engine",
            "freshness": now(),
            "workspace": slug,
            "workspaces": ws_mod.all_slugs(),
            "vault": str(paths.vault_path()),
            "lock": lock_status(),
            "daemon": dstatus,
            "breaker": breaker_state,
            "health": {"ok": True, "time": now(), "vault": str(paths.vault_path())},
            "trust_capability": cap,
            "trust_mode": tmode,
            "tasks": projected_tasks,
            "agents": agent_entries,
            "sessions": active_sessions_data,
            "leases": self._leases(query),
            "handoffs": self._handoffs(query),
            "context": self._context(query),
            "logs": self._logs(query),
            "graph": self._graph(query),
            "executors": executors,
            "capabilities": ui_capabilities,
        }
        if not hasattr(self.__class__, "_mc_cache"):
            self.__class__._mc_cache = {}
        self.__class__._mc_cache[cache_key] = {"ts": time.time(), "data": state_dict}
        return state_dict

    def _mission_control_capabilities(self, query):
        from . import models
        slug = self._workspace(query)
        executors = {
            name: models.get_executor_capabilities(name)
            for name in models.EXECUTOR_CAPABILITY_PROFILES
        }
        ui_capabilities = {
            "supports_diff_inspection": True,
            "supports_streaming_logs": True,
            "supports_filesystem_lease": True,
            "supports_attestation": True,
            "supports_cancellation": True,
            "supports_autonomous_board_pickup": False,
            "supports_drag_to_form_teams": False,
            "supports_speculative_health_bars": False,
            "supports_bearer_only_remote_control": False,
            "supports_unbacked_retry": False,
        }
        return {
            "provenance": "canonical_engine",
            "freshness": now(),
            "workspace": slug,
            "executors": executors,
            "capabilities": ui_capabilities,
        }

    def _mission_control_agents(self, query):
        from . import models
        slug = self._workspace(query)
        agent_entries = self._agents(query)
        if not hasattr(self.__class__, "_executor_cache"):
            self.__class__._executor_cache = {}
        for a in agent_entries:
            canonical = a["id"]
            if canonical not in self.__class__._executor_cache:
                adapter = models.get_executor_adapter("local_process", workspace=slug, agent=canonical)
                self.__class__._executor_cache[canonical] = adapter.describe()
            a["executor"] = dict(self.__class__._executor_cache[canonical])
        return {
            "provenance": "canonical_engine",
            "freshness": now(),
            "workspace": slug,
            "agents": agent_entries,
        }

    # ---- Workspace Cockpit & Portable Bundles (spec-20261112-1f8063 / Task 4) ----

    def _workspace_cockpit(self, query):
        from . import deliberation, evidence
        slug = self._workspace(query)
        task_id = query.get("task", "") or query.get("task_id", "")
        task_data = None
        if task_id:
            found = board.get_task(task_id, slug)
            if found:
                task_copy = dict(found[1])
                if "path" in task_copy:
                    task_copy["path"] = str(task_copy["path"]).replace("\\", "/")
                task_data = task_copy

        active_sessions = coordination.list_sessions(slug, active_only=True)
        leased_files = []
        sessions_copy = []
        for s in active_sessions:
            sc = dict(s)
            if "path" in sc:
                sc["path"] = str(sc["path"]).replace("\\", "/")
            sessions_copy.append(sc)
            if not task_id or str(sc.get("fm", {}).get("task_id", "")) == task_id:
                leased_files.extend(sc.get("fm", {}).get("leases", []))

        ws_info = ws_mod.entry(slug)
        ws_path = str(ws_info.get("path") or paths.vault_path()).replace("\\", "/")

        diff_text = self._compute_diff(slug, task_id)
        logs_text = self._compute_logs(slug, task_id)

        delib_record = None
        if task_id and deliberation.has_room(task_id, slug):
            delib_record = deliberation.get_room(task_id, slug)

        receipts = evidence.get_receipts(task_id=task_id, workspace=slug) if task_id else evidence.get_receipts(workspace=slug)
        claims = [r["fm"] for r in store.all_records("claims", [slug])][:20]

        return {
            "provenance": "canonical_engine",
            "freshness": now(),
            "workspace": slug,
            "path": ws_path,
            "task": task_data,
            "changed_files": sorted(set(leased_files)),
            "diff": diff_text,
            "logs": logs_text,
            "terminal_preview": {
                "supported": False,
                "reason": "PTY terminal preview not supported natively on Windows host",
            },
            "claims": claims,
            "leases": sessions_copy,
            "evidence": receipts,
            "reviews": {
                "deliberation": delib_record,
                "adjudicated": bool(delib_record and delib_record.get("decision")),
            },
        }

    def _compute_diff(self, slug, task_id=""):
        import subprocess
        
        try:
            res = subprocess.run(["git", "-C", str(paths.vault_path()), "diff", "--stat"],
                                 capture_output=True, text=True, timeout=5)
            stat = res.stdout
            res_full = subprocess.run(["git", "-C", str(paths.vault_path()), "diff"],
                                      capture_output=True, text=True, timeout=5)
            return {"stat": stat, "patch": res_full.stdout[:50000]}
        except Exception as exc:
            return {"stat": "", "patch": "", "error": str(exc)}

    def _compute_logs(self, slug, task_id=""):
        if not task_id:
            return ""
        from .paths import logs_dir
        log_file = logs_dir(slug) / f"{task_id}.log"
        if log_file.exists():
            try:
                text = log_file.read_text(encoding="utf-8", errors="replace")
                return text[-50000:]
            except Exception:
                return ""
        return ""

    def _workspace_diff(self, query):
        import subprocess
        
        rel_path = query.get("path", "").strip()
        cmd = ["git", "-C", str(paths.vault_path()), "diff"]
        if rel_path:
            cmd.extend(["--", rel_path])
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            return {
                "provenance": "canonical_engine",
                "freshness": now(),
                "path": rel_path,
                "diff": res.stdout,
            }
        except Exception as exc:
            return {
                "provenance": "canonical_engine",
                "freshness": now(),
                "path": rel_path,
                "diff": "",
                "error": str(exc),
            }

    def _workspace_export(self, query):
        slug = self._workspace(query)
        bundle = store.export_bundle(slug)
        return bundle

    def _workspace_import(self, body):
        bundle = body.get("bundle") or body
        target_ws = body.get("target_workspace", "") or self._workspace()
        result = store.import_bundle(bundle, target_ws)
        return result

    def _events_stream(self, query):
        """Authoritative Server-Sent Events (SSE) streaming endpoint."""
        slug = self._workspace(query)
        since_hdr = self.headers.get("Last-Event-ID", "")
        since_q = query.get("since", "")
        last_seq = 0
        try:
            if since_q:
                last_seq = int(since_q)
            elif since_hdr:
                last_seq = int(since_hdr)
        except (ValueError, TypeError):
            last_seq = 0

        try:
            heartbeat_interval = float(query.get("heartbeat", "15.0"))
        except (ValueError, TypeError):
            heartbeat_interval = 15.0

        try:
            limit = int(query.get("limit", "0"))
        except (ValueError, TypeError):
            limit = 0
        once = query.get("once", "0") in ("1", "true")

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True

        sent_count = 0
        last_heartbeat = time.time()

        def send_sse(event_data, event_type=None, event_id=None):
            msg = ""
            if event_id is not None:
                msg += f"id: {event_id}\n"
            if event_type:
                msg += f"event: {event_type}\n"
            body = json.dumps(event_data) if isinstance(event_data, (dict, list)) else str(event_data)
            for line in body.splitlines():
                msg += f"data: {line}\n"
            msg += "\n"
            self.wfile.write(msg.encode("utf-8"))
            self.wfile.flush()

        def send_ping():
            self.wfile.write(b": ping\n\n")
            self.wfile.flush()

        try:
            send_sse({
                "connected": True,
                "workspace": slug,
                "last_seq": last_seq,
                "time": now(),
            }, event_type="connected")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

        while True:
            new_events = []
            edir = events.events_dir(slug)
            if edir.is_dir():
                for fpath in sorted(edir.glob("*.jsonl")):
                    try:
                        with open(fpath, "r", encoding="utf-8") as f:
                            for line in f:
                                line = line.strip()
                                if not line:
                                    continue
                                try:
                                    ev = json.loads(line)
                                    seq = ev.get("sequence", 0)
                                    if seq > last_seq:
                                        new_events.append(ev)
                                except Exception:
                                    continue
                    except OSError:
                        continue

            new_events.sort(key=lambda e: e.get("sequence", 0))

            for ev in new_events:
                seq = ev.get("sequence", 0)
                ev_type = ev.get("event_type", "message")
                try:
                    send_sse(ev, event_type=ev_type, event_id=seq)
                    sent_count += 1
                    last_seq = seq
                    if limit > 0 and sent_count >= limit:
                        return
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return

            if once:
                return

            cur_time = time.time()
            if cur_time - last_heartbeat >= heartbeat_interval:
                try:
                    send_ping()
                    last_heartbeat = cur_time
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return

            time.sleep(0.1)

    def _logs_stream(self, query):
        """Authoritative SSE endpoint streaming live task / session execution logs."""
        from .paths import logs_dir
        slug = self._workspace(query)
        task_id = query.get("task", "") or query.get("task_id", "")
        once = query.get("once", "0") in ("1", "true")

        try:
            heartbeat_interval = float(query.get("heartbeat", "15.0"))
        except (ValueError, TypeError):
            heartbeat_interval = 15.0

        try:
            tail_lines = int(query.get("tail", "100"))
        except (ValueError, TypeError):
            tail_lines = 100

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True

        def send_sse(event_data, event_type=None, event_id=None):
            msg = ""
            if event_id is not None:
                msg += f"id: {event_id}\n"
            if event_type:
                msg += f"event: {event_type}\n"
            body = json.dumps(event_data) if isinstance(event_data, (dict, list)) else str(event_data)
            for line in body.splitlines():
                msg += f"data: {line}\n"
            msg += "\n"
            self.wfile.write(msg.encode("utf-8"))
            self.wfile.flush()

        def send_ping():
            self.wfile.write(b": ping\n\n")
            self.wfile.flush()

        def locate_log():
            ldir = logs_dir(slug)
            if not ldir.is_dir() or not task_id:
                return None
            exact = ldir / f"{task_id}.log"
            if exact.is_file():
                return exact
            transcripts = sorted(ldir.glob(f"{task_id}.*.transcript.log"), key=lambda p: p.stat().st_mtime, reverse=True)
            if transcripts:
                return transcripts[0]
            any_matches = sorted(ldir.glob(f"*{task_id}*"), key=lambda p: p.stat().st_mtime, reverse=True)
            if any_matches and any_matches[0].is_file():
                return any_matches[0]
            return None

        target_file = locate_log()
        try:
            send_sse({
                "connected": True,
                "workspace": slug,
                "task_id": task_id,
                "file": target_file.name if target_file else None,
                "status": "streaming" if target_file else "waiting",
                "time": now(),
            }, event_type="status")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

        file_obj = None
        seq = 0
        last_heartbeat = time.time()
        buf = ""

        try:
            if target_file and target_file.is_file():
                file_obj = open(target_file, "r", encoding="utf-8", errors="replace")
                all_lines = file_obj.readlines()
                emit_lines = all_lines[-tail_lines:] if tail_lines > 0 else all_lines
                for l in emit_lines:
                    seq += 1
                    send_sse({"line": l.rstrip("\r\n"), "task_id": task_id}, event_type="log", event_id=seq)

            while True:
                if once:
                    return

                if not file_obj:
                    target_file = locate_log()
                    if target_file and target_file.is_file():
                        file_obj = open(target_file, "r", encoding="utf-8", errors="replace")
                        send_sse({
                            "workspace": slug,
                            "task_id": task_id,
                            "file": target_file.name,
                            "status": "streaming",
                            "time": now(),
                        }, event_type="status")

                if file_obj:
                    new_chunk = file_obj.read()
                    if new_chunk:
                        buf += new_chunk
                        if "\n" in buf:
                            lines = buf.splitlines(True)
                            for l in lines[:-1]:
                                seq += 1
                                send_sse({"line": l.rstrip("\r\n"), "task_id": task_id}, event_type="log", event_id=seq)
                            buf = lines[-1] if not lines[-1].endswith("\n") else ""
                            if lines[-1].endswith("\n"):
                                seq += 1
                                send_sse({"line": lines[-1].rstrip("\r\n"), "task_id": task_id}, event_type="log", event_id=seq)
                                buf = ""

                cur_time = time.time()
                if cur_time - last_heartbeat >= heartbeat_interval:
                    send_ping()
                    last_heartbeat = cur_time

                time.sleep(0.15)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return
        finally:
            if file_obj:
                try:
                    file_obj.close()
                except Exception:
                    pass



    # ---- POST / DELETE ----

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/mcp":
            self.__class__._mc_cache = {}
        if path == "/mcp":
            principal = self._mcp_bearer_authorized()
            if principal is None:
                return
            try:
                message = self._body()
            except BrainError as exc:
                return self._error(exc, status=400)
            if not isinstance(message, dict):
                return self._mcp_response(400, {"error": "JSON-RPC request must be an object"})
            query = self._query()
            client_header = str(self.headers.get("X-MCP-Client") or "").strip().lower()
            mcpfs_client = (str(query.get("client", "")).lower() == "mcpfs"
                            or client_header == "mcpfs")
            from . import mcp_streamable
            prior_principal = getattr(self, "_request_principal", None)
            self._request_principal = principal
            try:
                try:
                    status, payload = mcp_streamable.handle_rpc(
                        self, message, principal, query, mcpfs_client=mcpfs_client)
                except Exception as exc:
                    if "id" not in message:
                        status, payload = 202, None
                    else:
                        status, payload = 200, {
                            "jsonrpc": "2.0", "id": message.get("id"),
                            "result": {"content": [{"type": "text",
                                                      "text": f"{type(exc).__name__}: {exc}"}],
                                       "isError": True},
                        }
            finally:
                if prior_principal is None:
                    del self._request_principal
                else:
                    self._request_principal = prior_principal
            headers = ({"Mcp-Session-Id": principal["grant_id"]}
                       if principal.get("kind") == "session" else {})
            return self._mcp_response(status, payload, headers)
        principal = self._mutation_authorized()
        if principal is None:
            return
        mutation_lock = None
        seat_context = None
        try:
            body = self._body()
            query = self._query()
            if (principal["kind"] == "session"
                    and not self._enforce_session_post(path, body, query, principal)):
                return
            mutation_lock = self._mutation_lock("POST", path,
                                                body.get("workspace", "") or self._workspace(query))
            mutation_lock.__enter__()
            if principal["kind"] == "session":
                actor_seat = board.resolve_agent(principal["seat"])
                actor = f"session:{actor_seat}"
                seat_context = board.seat_override(principal["seat"])
                seat_context.__enter__()
            else:
                actor, actor_seat = self._token_actor(body)
            if path == "/api/tasks":
                result = board.create_task(
                    title=body.get("title", ""), workspace=body.get("workspace", ""),
                    project=body.get("project", ""), spec_id=body.get("spec_id", ""),
                    agent=body.get("agent", ""), phase=body.get("phase", ""),
                    files=body.get("files", ""), actor=actor)
                return self._send({"success": True, **{k: str(v) for k, v in result.items()}})
            if path.startswith("/api/tasks/") and path.endswith("/move"):
                task_id = path.split("/")[3]
                result = board.move(task_id, body.get("status", ""),
                                    workspace=body.get("workspace", ""),
                                    agent=body.get("agent", ""), notes=body.get("notes", ""),
                                    force=bool(body.get("force")),
                                    tests=body.get("tests", ""), actor=actor)
                return self._send({"success": True, **result})
            if path.startswith("/api/tasks/") and path.endswith("/terminate"):
                task_id = path.split("/")[3]
                return self._send({"success": True, **self._terminate(task_id, body, actor)})
            if path.startswith("/api/tasks/") and path.endswith("/retry"):
                task_id = path.split("/")[3]
                return self._send({"success": True, **self._task_retry(task_id, body, actor)})
            if path.startswith("/api/tasks/") and path.endswith("/rerun"):
                task_id = path.split("/")[3]
                return self._send({"success": True, **self._task_rerun(task_id, body, actor)})
            if path.startswith("/api/tasks/") and path.endswith("/pause"):
                task_id = path.split("/")[3]
                return self._send({"success": True, **self._task_pause(task_id, body, actor)})
            if path.startswith("/api/tasks/") and path.endswith("/revalidate"):
                task_id = path.split("/")[3]
                return self._send({"success": True, **self._task_revalidate(task_id, body, actor)})
            if path.startswith("/api/tasks/") and path.endswith("/approve"):
                task_id = path.split("/")[3]
                return self._send({"success": True, **self._task_approve(task_id, body, actor)})
            if path.startswith("/api/tasks/") and path.endswith("/reject"):
                task_id = path.split("/")[3]
                return self._send({"success": True, **self._task_reject(task_id, body, actor)})
            if path == "/api/dispatch":
                result = dispatch.dispatch(body.get("task_id", ""), agent=body.get("agent", ""),
                                           workspace=body.get("workspace", ""),
                                           tab=bool(body.get("tab")))
                status = 200 if result.get("ok") else 409
                return self._send(result, status=status)
            if path == "/api/auto-cycle":
                result = daemon.auto_cycle(workspace=body.get("workspace", ""),
                                           project=body.get("project", ""),
                                           tab=bool(body.get("tab")))
                return self._send(result, status=200 if result.get("ok") else 409)
            if path == "/api/breaker/reset":
                from . import breaker
                slug = body.get("workspace") or self._workspace(self._query())
                agent_name = str(body.get("agent") or "").strip()
                cb = breaker.load_breaker(slug, store.config())
                cb.reset(agent_name)
                breaker.save_breaker(slug, cb)
                data = cb.snapshot()
                data["workspace"] = slug
                return self._send({"success": True, **data})
            if path == "/api/integrations":
                from . import broker
                entry = broker.register_integration(
                    integration_id=body.get("id", ""),
                    base_url=body.get("base_url", ""),
                    auth_mode=body.get("auth_mode", "bearer"),
                    header_name=body.get("header_name", ""),
                    query_param=body.get("query_param", ""),
                    secret_value=body.get("secret", ""),
                    enabled=bool(body.get("enabled", True)),
                    held=bool(body.get("held", False)),
                )
                return self._send({"success": True, "integration": entry})
            if path == "/api/secrets":
                from . import sealed_secrets
                ref = str(body.get("ref") or "").strip()
                use = body.get("use") or {}
                value = body.get("value", "")
                sealed_secrets.put_secret(ref, use, value)
                return self._send({"success": True, "ref": ref, "use": sealed_secrets.clean_use(use)})
            if path == "/api/secrets/release":
                from . import sealed_secrets
                ref = str(body.get("ref") or "").strip()
                use = sealed_secrets.release_held(ref)
                return self._send({"success": True, "ref": ref, "use": use})
            if path == "/api/claims":
                return self._send({"success": True, **knowledge.add(
                    text=body.get("text", ""), workspace=body.get("workspace", ""),
                    source=body.get("source", ""), tags=body.get("tags", ""),
                    confidence=body.get("confidence", 0.9), scope=body.get("scope", ""))})
            if path == "/api/notes":
                return self._send({"success": True, **coordination.post(
                    text=body.get("text", ""), workspace=body.get("workspace", ""),
                    project=body.get("project", ""), tags=body.get("tags", ""),
                    agent=actor_seat, topic=body.get("topic", ""))})
            if path == "/api/squad":
                return self._send({"success": True, **squad.save_squad(
                    body, body.get("workspace") or self._workspace(self._query()))})
            if path == "/api/squad/role":
                return self._send({"success": True, **squad.set_role(
                    role=body.get("role", ""),
                    agent=body.get("agent", ""),
                    workspace=body.get("workspace") or self._workspace(self._query()))})
            if path == "/api/squad/auto":
                return self._send({"success": True, **squad.decide_roles(
                    workspace=body.get("workspace") or self._workspace(self._query()),
                    force=bool(body.get("force", False)),
                    actor=actor)})
            if path == "/api/squad/claim":
                return self._send({"success": True, **squad.claim_role(
                    role=body.get("role", ""),
                    agent=body.get("agent", ""),
                    workspace=body.get("workspace") or self._workspace(self._query()),
                    reason=body.get("reason", ""))})
            if path == "/api/deliberation/open":
                return self._send({"success": True, **deliberation.open_room(
                    task_id=body.get("task_id") or body.get("task", ""),
                    workspace=body.get("workspace") or self._workspace(self._query()),
                    risk=body.get("risk", "normal"),
                    mode=body.get("mode", "normal"),
                    participants=body.get("participants"),
                    domains=body.get("domains"),
                    max_rounds=_int(body.get("max_rounds"), 3),
                    actor=actor)})
            if path == "/api/deliberation/post":
                return self._send({"success": True, **deliberation.post_message(
                    task_id=body.get("task_id") or body.get("task", ""),
                    sender=actor_seat,
                    msg_type=body.get("type", "MESSAGE"),
                    body=body.get("body") or body.get("text", ""),
                    recipient=body.get("recipient", ""),
                    severity=body.get("severity", "medium"),
                    references=body.get("references"),
                    workspace=body.get("workspace") or self._workspace(self._query()))})
            if path == "/api/deliberation/adjudicate":
                result = deliberation.adjudicate(
                    task_id=body.get("task_id") or body.get("task", ""),
                    workspace=body.get("workspace") or self._workspace(self._query()),
                    actor=actor,
                    force=bool(body.get("force")))
                return self._send(result, status=200 if result.get("ok") else 409)
            if path == "/api/sweep":
                changed = maintenance.sweep(workspace=body.get("workspace", ""),
                                           commit=bool(body.get("commit")), quiet=True)
                return self._send({"success": True, "flagged": len(changed),
                                   "items": [{"id": i, "why": w} for i, w in changed]})
            if path == "/api/goals":
                result = goals.propose_goal(
                    goal=body.get("goal", ""),
                    tasks=body.get("tasks", []),
                    spec=body.get("spec"),
                    workspace=body.get("workspace", ""),
                    project=body.get("project", ""),
                    actor=actor,
                )
                return self._send(result)
            if path == "/api/setup":
                return self._send({"success": True,
                                   "actions": agents.configure(dry_run=bool(body.get("dry_run")))})
            if path == "/api/sessions":
                return self._send({"success": True, **coordination.start(
                    agent=body.get("agent", "") or actor_seat,
                    workspace=body.get("workspace", ""),
                    project=body.get("project", ""), task=body.get("task", ""),
                    task_id=body.get("task_id", ""), files=body.get("files", ""),
                    branch=body.get("branch", ""), worktree=body.get("worktree", ""),
                    lease_mins=_int(body.get("lease_mins")),
                    force=bool(body.get("force")))})
            if path.startswith("/api/sessions/") and path.endswith("/update"):
                return self._send({"success": True, **self._update_session_cached(
                    path.split("/")[3], body, body.get("workspace", ""))})
            if path.startswith("/api/sessions/") and path.endswith("/reserve"):
                return self._send({"success": True, **coordination.reserve(
                    path.split("/")[3], body.get("files", ""),
                    lease_mins=_int(body.get("lease_mins")),
                    workspace=body.get("workspace", ""),
                    force=bool(body.get("force")))})
            if path.startswith("/api/sessions/") and path.endswith("/end"):
                ended = coordination.end(
                    path.split("/")[3], summary=body.get("summary", ""),
                    target_agent=body.get("target_agent", ""),
                    next_steps=body.get("next_steps", ""),
                    modified_files=body.get("modified_files", ""),
                    test_status=body.get("test_status", ""),
                    workspace=body.get("workspace", ""))
                if principal["kind"] == "session":
                    grants.revoke_session_grant(principal["grant_id"],
                                                reason="session_ended")
                else:
                    grants.revoke_session_grants_for(
                        seat=str(ended.get("agent") or ""),
                        workspace=str(ended.get("workspace") or body.get("workspace") or ""),
                        task_id=str(ended.get("task_id") or ""),
                        reason="session_ended")
                return self._send({"success": True, **ended})
            if path.startswith("/api/claims/") and path.endswith("/elevate"):
                return self._send({"success": True, **knowledge.elevate(
                    path.split("/")[3], maturity=body.get("maturity", "canonical"),
                    workspace=body.get("workspace", ""), note=body.get("note", ""))})
            if path.startswith("/api/claims/") and path.endswith("/review"):
                return self._send({"success": True, **knowledge.review(
                    path.split("/")[3], workspace=body.get("workspace", ""),
                    note=body.get("note", ""))})
            if path.startswith("/api/claims/") and path.endswith("/dispute"):
                return self._send({"success": True, **knowledge.dispute(
                    path.split("/")[3], reason=body.get("reason", ""),
                    by=body.get("by", ""))})
            if path.startswith("/api/claims/") and path.endswith("/supersede"):
                return self._send({"success": True, **knowledge.supersede(
                    path.split("/")[3], body.get("new_claim_id", ""))})
            if path == "/api/promote":
                return self._send({"success": True, **knowledge.promote(
                    body.get("context_id", ""), workspace=body.get("workspace", ""),
                    confidence=body.get("confidence", 0.9), tags=body.get("tags", ""))})
            if path == "/api/specs":
                return self._send({"success": True, **board.create_spec(
                    title=body.get("title", ""), spec=body.get("spec", ""),
                    workspace=body.get("workspace", ""),
                    project=body.get("project", ""), phases=body.get("phases", ""))})
            if path == "/api/workspaces":
                return self._send({"success": True, **self._workspaces_write(body)})
            if path == "/api/workspace/import":
                return self._send({"success": True, **self._workspace_import(body)})
        except (ReviewGate, LeaseConflict, CycleDetectedError, DeliberationGate) as exc:
            return self._error(exc, 409)
        except NotFound as exc:
            return self._error(exc, 404)
        except TimeoutError as exc:
            return self._busy(exc)
        except BrainError as exc:
            return self._error(exc, 400)
        except Exception as exc:
            return self._error(exc, 500)
        finally:
            if seat_context is not None:
                seat_context.__exit__(None, None, None)
            if mutation_lock is not None:
                mutation_lock.__exit__(None, None, None)
        return self._send({"error": f"unknown endpoint {path}"}, status=404)

    def _terminate(self, task_id, body, actor):
        slug = body.get("workspace", "")
        found = board.get_task(task_id, slug)
        if not found:
            raise NotFound(f"task {task_id} not found")
        slug = found[0]
        for session in coordination.list_sessions(workspace=slug, active_only=True):
            if str(session["fm"].get("task_id")) == task_id:
                coordination.end(session["id"], summary="terminated by operator",
                                 workspace=slug)
        grants.revoke_session_grants_for(workspace=slug, task_id=task_id,
                                         reason="task_terminated")
        return board.move(task_id, "done", workspace=slug, agent="operator",
                          notes="terminated by operator", force=True, actor=actor)

    def _task_retry(self, task_id, body, actor):
        slug = body.get("workspace", "")
        found = board.get_task(task_id, slug)
        if not found:
            raise NotFound(f"task {task_id} not found")
        slug = found[0]
        allow_unbacked = bool(body.get("force"))
        if not allow_unbacked:
            from .evidence import witness_available
            if not witness_available():
                raise BrainError("retry refused: unbacked automatic retry is disabled under bootstrap trust")
        daemon.clear_attempts(task_id, slug)
        return board.move(task_id, "ready", workspace=slug, actor=actor, notes="retry authorized by operator")

    def _task_rerun(self, task_id, body, actor):
        slug = body.get("workspace", "")
        found = board.get_task(task_id, slug)
        if not found:
            raise NotFound(f"task {task_id} not found")
        slug = found[0]
        for session in coordination.list_sessions(workspace=slug, active_only=True):
            if str(session["fm"].get("task_id")) == task_id:
                coordination.end(session["id"], summary="re-run initiated by operator", workspace=slug)
        daemon.clear_attempts(task_id, slug)
        board.move(task_id, "ready", workspace=slug, actor=actor, notes="re-run initiated by operator")
        return dispatch.dispatch(task_id, workspace=slug)

    def _task_pause(self, task_id, body, actor):
        slug = body.get("workspace", "")
        found = board.get_task(task_id, slug)
        if not found:
            raise NotFound(f"task {task_id} not found")
        slug = found[0]
        for session in coordination.list_sessions(workspace=slug, active_only=True):
            if str(session["fm"].get("task_id")) == task_id:
                coordination.end(session["id"], summary="paused by operator", workspace=slug)
        grants.revoke_session_grants_for(workspace=slug, task_id=task_id,
                                         reason="task_paused")
        return board.move(task_id, "blocked", workspace=slug, actor=actor, notes="paused by operator")

    def _task_revalidate(self, task_id, body, actor):
        slug = body.get("workspace", "")
        found = board.get_task(task_id, slug)
        if not found:
            raise NotFound(f"task {task_id} not found")
        slug = found[0]
        task_record = found[1]
        spec_id = task_record.get("fm", {}).get("spec_id")
        return {
            "task_id": task_id,
            "status": "needs_revalidation",
            "spec_id": spec_id,
            "revalidated_by": actor,
            "action": "revalidate",
        }

    def _task_approve(self, task_id, body, actor):
        slug = body.get("workspace", "")
        found = board.get_task(task_id, slug)
        if not found:
            raise NotFound(f"task {task_id} not found")
        slug = found[0]
        notes = body.get("notes") or "approved by reviewer"
        tests = body.get("tests", "")
        force = bool(body.get("force", False))
        return board.move(task_id, "done", workspace=slug, actor=actor, notes=notes, tests=tests, force=force)

    def _task_reject(self, task_id, body, actor):
        slug = body.get("workspace", "")
        found = board.get_task(task_id, slug)
        if not found:
            raise NotFound(f"task {task_id} not found")
        slug = found[0]
        reason = body.get("reason") or body.get("notes") or "rejected by reviewer"
        return board.move(task_id, "ready", workspace=slug, actor=actor, notes=f"rejected: {reason}")

    def do_DELETE(self):
        self.__class__._mc_cache = {}
        path = urlparse(self.path).path
        if path == "/mcp":
            principal = self._mcp_bearer_authorized()
            if principal is None:
                return
            if principal.get("kind") == "session":
                grants.revoke_session_grant(principal["grant_id"],
                                            reason="mcp_session_closed")
            return self._mcp_response(204)
        principal = self._mutation_authorized()
        if principal is None:
            return
        if principal["kind"] == "session":
            return self._error(BrainError("DELETE is operator-only"), status=403)
        mutation_lock = None
        try:
            mutation_lock = self._mutation_lock("DELETE", path, self._workspace())
            mutation_lock.__enter__()
            if path.startswith("/api/integrations/"):
                from . import broker
                iid = path.split("/")[3]
                if not broker.remove_integration(iid):
                    return self._error(NotFound(f"integration {iid} not found"), 404)
                return self._send({"success": True, "deleted": iid})
            if path.startswith("/api/tasks/"):
                task_id = path.split("/")[3]
                slug = self._query().get("workspace", "")
                found = board.get_task(task_id, slug)
                if not found:
                    return self._error(NotFound(f"task {task_id} not found"), 404)
                slug = found[0]
                path_on_disk = found[1]["path"]
                store.delete_record("tasks", task_id, workspace=slug)
                from . import vcs
                vcs.commit(f"task {task_id}: deleted by operator", paths=[path_on_disk])
                return self._send({"success": True, "deleted": task_id, "workspace": slug})
        except BrainError as exc:
            return self._error(exc, 400)
        except TimeoutError as exc:
            return self._busy(exc)
        finally:
            if mutation_lock is not None:
                mutation_lock.__exit__(None, None, None)
        return self._send({"error": f"unknown endpoint {path}"}, status=404)

    def do_PATCH(self):
        self.__class__._mc_cache = {}
        principal = self._mutation_authorized()
        if principal is None:
            return
        if principal["kind"] == "session":
            return self._error(BrainError("PATCH is operator-only"), status=403)
        mutation_lock = self._mutation_lock("PATCH", urlparse(self.path).path, self._workspace())
        try:
            mutation_lock.__enter__()
            return self._send({"error": "PATCH is not supported"}, status=405)
        except TimeoutError as exc:
            return self._busy(exc)
        finally:
            mutation_lock.__exit__(None, None, None)

    def do_PUT(self):
        self.__class__._mc_cache = {}
        return self._send({"error": "PUT is not supported"}, status=405)

    # ---- static ----

    def _static(self, path):
        if not dist_dir().exists():
            return self._send(
                "Second Brain API is running, but there is no built dashboard.\n"
                "Run `npm install && npm run build`, or `npm run dev` for the dev server.\n"
                "Universal agent entry point: GET /agent/bootstrap\n",
                content_type="text/plain; charset=utf-8")
        target = dist_dir() / (path.lstrip("/") or "index.html")
        if not target.is_file():
            target = dist_dir() / "index.html"
        mime, _ = mimetypes.guess_type(str(target))
        try:
            content = target.read_bytes()
        except OSError as exc:
            return self._error(exc, 500)
        self.send_response(200)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        if target.name == "index.html":
            self._set_session_cookie()
        self.end_headers()
        self.wfile.write(content)


def _lab(text, limit: int = 42) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _human(stamp: str) -> str:
    from .paths import time_ago
    return time_ago(stamp) if stamp else ""


def main(port: int = PORT, host: str = HOST) -> int:
    stdout_utf8()
    ensure_token()
    l0.write("")
    from . import broker
    brk = broker.IntegrationBroker()
    brk.start()
    dispatch.set_active_broker(brk)
    try:
        server = ThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        brk.stop()
        dispatch.set_active_broker(None)
        # A raw traceback here is unhelpful: the usual cause is another service on the
        # port (a project's own API, or a second brain), and the fix is a different port.
        print(f"could not listen on {host}:{port} — {exc}\n"
              f"something else is already using that port; pick another with "
              f"`brain serve --port <n>`", file=sys.stderr)
        return 1
    print("=" * 62)
    print(f"  Second Brain — Mission Control  http://{host}:{port}")
    print(f"  vault: {paths.vault_path()}")
    print(f"  broker: {brk.url}")
    print(f"  agents reach it with:  curl -s http://{host}:{port}/agent/bootstrap")
    print("=" * 62)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down")
    finally:
        dispatch.set_active_broker(None)
        brk.stop()
        server.server_close()
    return 0
