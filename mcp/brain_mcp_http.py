#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP-over-HTTP proxy shim for the second-brain vault.

MCP stdio JSON-RPC front end that maps the mcp/brain_mcp.py tool surface onto
the one running brain.http engine (reads GET /api/*, writes POST with the
bearer token). No engine logic lives here; the shim never touches vault files.

Seat identity: the token's serving seat is the SERVER's BRAIN_AGENT, but an
explicit agent named in a write body wins over that seat (bootstrap parity
with the CLI's BRAIN_AGENT assertion) — that is how a proxy write lands as
the caller, not the token seat. Proof lives in cards t-20261112-cabfb7 /
t-20261112-cc5a18.

Robustness: while a builder holds the vault .lock in bursts, POST /api/*
answers 503 "could not acquire .lock within 0.25s". _rest retries that one
error with bounded backoff (5 tries, 0.5s doubling to 2s) and never touches
the .lock itself; every other status is reported immediately.

Honesty rule: a tool or parameter whose behaviour has no REST endpoint stays
in tools/list but tools/call returns an explicit MAPPING GAP error — the shim
never drops a tool or fakes a response. Same for parameters the endpoint
would silently ignore on a write.

Spec: workspaces/second-brain/specs/spec-20261112-3a2314.md
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_DEFAULT_VAULT = Path(__file__).resolve().parent.parent


def _vault() -> Path:
    """Resolve the vault at call time so a test can repoint it after import."""
    return Path(os.environ.get("SECOND_BRAIN_VAULT") or _DEFAULT_VAULT)


def __getattr__(name: str):
    if name == "VAULT":
        return _vault()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

PORT = int(os.environ.get("SECOND_BRAIN_PORT", "8000"))
BASE = f"http://127.0.0.1:{PORT}"
SEAT = os.environ.get("BRAIN_AGENT", "codex")
PROTOCOL_VERSION = "2024-11-05"
SESSION_TOKEN_ENV = "BRAIN_SESSION_TOKEN"
_SESSION_POLICY_CACHE = {}
FIXED_RESOURCES = (
    ("brain://session/BRIEF.md", "text/markdown", 5000,
     "Role duties, L0 brief, and read-only rules"),
    ("brain://session/whoami.json", "application/json", 0,
     "Bound seat, role, workspace, and active session"),
    ("brain://session/work/task.md", "text/markdown", 0,
     "Active task card for this session"),
    ("brain://session/work/spec.md", "text/markdown", 5000,
     "Upstream spec linked to the active task"),
    ("brain://session/work/leases.txt", "text/plain", 0,
     "Currently leased files for this session"),
    ("brain://session/work/scratchpad.md", "text/markdown", 0,
     "Recent context notes for this workspace/task"),
    ("brain://workspace/board.md", "text/markdown", 0,
     "Workspace kanban snapshot"),
    ("brain://workspace/claims.jsonl", "application/x-ndjson", 0,
     "Active workspace + global claims"),
)


class GapError(Exception):
    """A tool or parameter has no REST endpoint; it is reported, never faked."""


# ---- REST plumbing --------------------------------------------------------

def _token():
    # A scoped token is selected per call so one shim process can serve many clients.
    if SESSION_TOKEN_ENV in os.environ:
        return os.environ.get(SESSION_TOKEN_ENV, "").strip()
    # read at call time, never printed, never cached
    return (_vault() / ".trust" / "http-token").read_text(encoding="utf-8").strip()


def reset_session_cache():
    _SESSION_POLICY_CACHE.clear()


def _session_policy():
    token = _token()
    key = (token, BASE)
    if key not in _SESSION_POLICY_CACHE:
        if token.startswith("sbg_"):
            policy = _get("/api/session/policy", {"client": "mcpfs"})
            if not isinstance(policy, dict) or policy.get("kind") != "session":
                raise RuntimeError("invalid session policy response")
            if not isinstance(policy.get("allowed_tools"), list):
                raise RuntimeError("session policy is missing allowed_tools")
            _SESSION_POLICY_CACHE[key] = policy
        else:
            _SESSION_POLICY_CACHE[key] = {"kind": "operator", "allowed_tools": None}
    return _SESSION_POLICY_CACHE[key]


def _rest(method, path, params=None, body=None, raw=False):
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(
            {k: v for k, v in params.items() if v not in ("", None, False)})
    headers = {"Authorization": "Bearer " + _token()}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                payload = resp.read().decode("utf-8")
            break
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            try:
                detail = json.loads(detail).get("error", detail)
            except ValueError:
                pass
            if exc.code != 503 or attempt == 4:
                raise RuntimeError(f"HTTP {exc.code} from {path}: {detail}")
            # 503 is the vault-lock burst ("could not acquire .lock ...");
            # back off and try again: 0.5s, 1s, 2s, 2s.
            time.sleep(min(0.5 * 2 ** attempt, 2.0))
    if raw:
        return payload
    try:
        return json.loads(payload)
    except ValueError:
        return payload


def _get(path, params=None, raw=False):
    return _rest("GET", path, params=params, raw=raw)


def _post(path, body):
    return _rest("POST", path, body=body)


def _jout(payload):
    if isinstance(payload, str):
        return payload
    return json.dumps(payload, indent=2, ensure_ascii=False)


_DEFAULT_WS = None


def default_workspace():
    """The vault's default workspace, resolved from /api/status once."""
    global _DEFAULT_WS
    if _DEFAULT_WS is None:
        _DEFAULT_WS = _get("/api/status").get("default_workspace", "")
    return _DEFAULT_WS


def _scope(a):
    """Scoped GET endpoints demand workspace=<slug> or all=1 (server-enforced)."""
    if a.get("all_workspaces") or a.get("all"):
        if _session_policy().get("kind") == "session":
            _workspace_arg(a)
        return {"all": True}
    return {"workspace": _workspace_arg(a, allow_empty_operator=False)}


def _canonical_seat(value):
    value = str(value or "").strip().lower()
    aliases = {"claude-code": "claude", "qoder-cli": "qoder", "qodercli": "qoder",
               "antigravity": "agy", "antigravity-cli": "agy",
               "antigravity-ide": "agy", "open-code": "opencode"}
    return aliases.get(value, value)


def _actor_arg(a, field="agent"):
    policy = _session_policy()
    requested = str(a.get(field) or "").strip()
    if policy.get("kind") == "session":
        seat = str(policy.get("seat") or "")
        if requested and _canonical_seat(requested) != _canonical_seat(seat):
            raise GapError(f"ROLE GATE: session seat {seat} cannot act as {requested}")
        return seat
    return requested or SEAT


def _workspace_arg(a, allow_empty_operator=True):
    policy = _session_policy()
    requested = str(a.get("workspace") or "").strip()
    if policy.get("kind") == "session":
        if a.get("all_workspaces") or a.get("all"):
            raise GapError("ROLE GATE: session grants cannot access all workspaces")
        workspace = str(policy.get("workspace") or "")
        if requested and requested != workspace:
            raise GapError("ROLE GATE: session grant is bound to another workspace")
        return workspace
    if requested:
        return requested
    return "" if allow_empty_operator else default_workspace()


def _agent_arg(a):
    # the calling seat, unless the caller explicitly named one
    return _actor_arg(a)


def _refuse(param, endpoint):
    raise GapError(f"MAPPING GAP: {endpoint} has no '{param}' parameter; "
                   f"the shim refuses to silently drop it — see card "
                   f"t-20261112-eb8048")


# ---- tool handlers (mapped surface) ----------------------------------------

def h_bootstrap(a):
    return _jout(_get("/agent/bootstrap", {"agent": _actor_arg(a),
                                           "workspace": _workspace_arg(a)},
                      raw=True))


def h_workspaces(a):
    action = a.get("action") or "list"
    if action == "list":
        return _jout(_get("/api/workspaces"))
    if action not in ("add", "bind", "remove"):
        raise GapError(f"MAPPING GAP: brain_workspaces action '{action}' is "
                       f"unknown; list/add/bind/remove map to "
                       f"GET/POST /api/workspaces")
    return _jout(_post("/api/workspaces", {
        "action": action, "name": a.get("name", ""), "path": a.get("path", ""),
        "description": a.get("description", ""),
        "default": bool(a.get("default"))}))


def h_post(a):
    if a.get("to"):
        raise GapError("MAPPING GAP: /api/notes has no 'to' parameter; attested "
                       "direct-message routing (brain_post to=) is not exposed "
                       "over HTTP")
    return _jout(_post("/api/notes", {"text": a.get("text", ""),
                                      "project": a.get("project", ""),
                                      "tags": a.get("tags", ""),
                                      "topic": a.get("topic", ""),
                                      "agent": _actor_arg(a),
                                      "workspace": _workspace_arg(a)}))


def h_read(a):
    params = _scope(a)
    params.update({"q": a.get("query", ""), "project": a.get("project", ""),
                   "agent": _actor_arg(a) if a.get("agent") else "",
                   "topic": a.get("topic", ""),
                   "limit": a.get("limit", 0)})
    return _jout(_get("/api/notes", params))


def h_recall(a):
    if a.get("maturity"):
        _refuse("maturity", "/api/recall")
    if a.get("include_withheld"):
        _refuse("include_withheld", "/api/recall")
    params = _scope(a)
    params.update({"q": a.get("query", ""), "tag": a.get("tag", ""),
                   "status": a.get("status", ""), "limit": a.get("limit", 0)})
    return _jout(_get("/api/recall", params))


def h_claim(a):
    if a.get("maturity"):
        _refuse("maturity", "/api/claims")
    return _jout(_post("/api/claims", {"text": a.get("text", ""),
                                       "source": a.get("source", ""),
                                       "tags": a.get("tags", ""),
                                       "confidence": a.get("confidence", 0.9),
                                       "scope": a.get("scope", ""),
                                       "workspace": _workspace_arg(a)}))


def h_task_create(a):
    policy = _session_policy()
    target_agent = (a.get("agent", "") if policy.get("kind") == "session"
                    else _agent_arg(a))
    return _jout(_post("/api/tasks", {"title": a.get("title", ""),
                                      "project": a.get("project", ""),
                                      "spec_id": a.get("spec_id", ""),
                                      "agent": target_agent,
                                      "phase": a.get("phase", ""),
                                      "files": a.get("files", ""),
                                      "workspace": _workspace_arg(a)}))


def h_move(a):
    policy = _session_policy()
    target_agent = (a.get("agent", "")
                    if policy.get("kind") == "session"
                    and policy.get("role") in ("planner", "orchestrator")
                    else _agent_arg(a))
    return _jout(_post(f"/api/tasks/{a.get('task_id', '')}/move",
                       {"status": a.get("status", ""),
                        "agent": target_agent,
                        "notes": a.get("notes", ""),
                        "tests": a.get("tests", ""),
                        "workspace": _workspace_arg(a)}))


def h_tasks(a):
    data = _get("/api/tasks", _scope(a) | {"project": a.get("project", ""),
                                           "status": a.get("status", "")})
    if a.get("agent"):
        needle = _actor_arg(a).lower()
        data = [t for t in data if needle in (
            str(t.get("agent", "")).lower(),
            str((t.get("assignee") or {}).get("name", "")).lower(),
            str((t.get("assignee") or {}).get("code", "")).lower())]
    return _jout(data)


def h_specs(a):
    return _jout(_get("/api/specs", _scope(a) | {"project": a.get("project", "")}))


def h_dispatch(a):
    if a.get("wait"):
        _refuse("wait", "/api/dispatch")
    policy = _session_policy()
    target_agent = (a.get("agent", "") if policy.get("kind") == "session"
                    else _agent_arg(a))
    return _jout(_post("/api/dispatch", {"task_id": a.get("task_id", ""),
                                         "agent": target_agent,
                                         "tab": a.get("open_tab", False),
                                         "workspace": _workspace_arg(a)}))


def h_auto_cycle(a):
    return _jout(_post("/api/auto-cycle", {"project": a.get("project", ""),
                                           "workspace": _workspace_arg(a),
                                           "tab": a.get("open_tab", False)}))


def h_runs(a):
    data = _get("/api/runs", {"workspace": _workspace_arg(a)})
    limit = a.get("limit", 0)
    return _jout(data[:limit] if limit else data)


def h_squad(a):
    action = a.get("action") or "show"
    ws = _workspace_arg(a, allow_empty_operator=False)
    if a.get("name"):
        _refuse("name", "/api/squad*")
    if a.get("reason") and action == "claim":
        _refuse("reason", "/api/squad/claim")
    if action == "show":
        return _jout(_get("/api/squad", {"workspace": ws}))
    if action == "set":
        return _jout(_post("/api/squad/role", {"role": a.get("role", ""),
                                               "agent": _actor_arg(a),
                                               "workspace": ws}))
    if action == "claim":
        return _jout(_post("/api/squad/claim", {"role": a.get("role", ""),
                                                "agent": _actor_arg(a),
                                                "workspace": ws}))
    if action == "auto":
        return _jout(_post("/api/squad/auto", {"workspace": ws,
                                               "force": a.get("force", False)}))
    raise GapError(f"MAPPING GAP: brain_squad action '{action}' (init) has no "
                   f"write endpoint that accepts a squad payload")


def h_role(a):
    action = a.get("action") or "show"
    ws = _workspace_arg(a, allow_empty_operator=False)
    if a.get("reason"):
        _refuse("reason", "/api/squad/role + /api/squad/auto")
    if action == "show":
        return _jout(_get("/api/seats", {"workspace": ws}))
    if action == "claim":
        return _jout(_post("/api/squad/role", {"role": a.get("role", ""),
                                               "agent": _actor_arg(a),
                                               "workspace": ws}))
    if action == "auto":
        return _jout(_post("/api/squad/auto", {"workspace": ws,
                                               "force": a.get("force", False)}))
    raise GapError(f"MAPPING GAP: brain_role action '{action}' is unknown")


def h_status(a):
    if a.get("workspace"):
        _workspace_arg(a)
        _refuse("workspace", "/api/status (vault-wide only)")
    return _jout(_get("/api/status"))


def h_sweep(a):
    return _jout(_post("/api/sweep", {"workspace": _workspace_arg(a),
                                      "commit": a.get("commit", False)}))


def h_brief(a):
    return _jout(_get("/api/brief", {"workspace": _workspace_arg(a)},
                      raw=True))


# ---- round-2 handlers (the former mapping gaps) ----------------------------

def h_whoami(a):
    return _jout(_get("/api/whoami", {"agent": _actor_arg(a),
                                      "workspace": _workspace_arg(a)}))


def h_doctor(a):
    return _jout(_get("/api/doctor"))


def h_start(a):
    return _jout(_post("/api/sessions", {
        "agent": _actor_arg(a), "project": a.get("project", ""),
        "task": a.get("task", ""), "task_id": a.get("task_id", ""),
        "files": a.get("files", ""), "branch": a.get("branch", ""),
        "worktree": a.get("worktree", ""), "lease_mins": a.get("lease_mins", 0),
        "force": bool(a.get("force")), "workspace": _workspace_arg(a)}))


def h_update(a):
    return _jout(_post(f"/api/sessions/{a.get('session_id', '')}/update", {
        "progress": a.get("progress", ""), "files": a.get("files", ""),
        "extend_lease_mins": a.get("extend_lease_mins", 0),
        "workspace": _workspace_arg(a)}))


def h_reserve(a):
    return _jout(_post(f"/api/sessions/{a.get('session_id', '')}/reserve", {
        "files": a.get("files", ""), "lease_mins": a.get("lease_mins", 0),
        "force": bool(a.get("force")), "workspace": _workspace_arg(a)}))


def h_end(a):
    return _jout(_post(f"/api/sessions/{a.get('session_id', '')}/end", {
        "summary": a.get("summary", ""), "target_agent": a.get("target_agent", ""),
        "next_steps": a.get("next_steps", ""),
        "modified_files": a.get("modified_files", ""),
        "test_status": a.get("test_status", ""),
        "workspace": _workspace_arg(a)}))


def h_sessions(a):
    params = _scope(a)
    params.update({"agent": _actor_arg(a) if a.get("agent") else "",
                   "project": a.get("project", ""),
                   "active": a.get("active_only", False)})
    return _jout(_get("/api/sessions", params))


def h_check_files(a):
    params = {"files": a.get("files", "")}
    workspace = _workspace_arg(a)
    if workspace:
        params["workspace"] = workspace
    return _jout(_get("/api/check-files", params))


def h_wait(a):
    """Client-side poll of the notes feed every 2s until new notes arrive or
    the timeout expires. No server SSE; a timeout is reported, never faked."""
    timeout = int(a.get("timeout") or 60)
    params = _scope(a)
    params.update({"topic": a.get("topic", ""),
                   "agent": _actor_arg(a) if a.get("agent") else "",
                   "limit": 50})
    after = str(a.get("after", "") or "")
    deadline = time.time() + timeout
    baseline = {n.get("id") for n in _get("/api/notes", params)}
    while True:
        for note in _get("/api/notes", params):
            if note.get("id") in baseline:
                continue
            if after and str(note.get("created", "")) <= after:
                continue
            return _jout([note])
        if time.time() >= deadline:
            return _jout({"status": "timeout", "waited_s": timeout,
                          "message": "no new context notes arrived before the "
                                     "deadline; poll again to keep waiting"})
        time.sleep(2)


def h_elevate(a):
    return _jout(_post(f"/api/claims/{a.get('claim_id', '')}/elevate", {
        "maturity": a.get("maturity", "canonical"), "note": a.get("note", ""),
        "workspace": _workspace_arg(a)}))


def h_review(a):
    return _jout(_post(f"/api/claims/{a.get('claim_id', '')}/review", {
        "note": a.get("note", ""), "workspace": _workspace_arg(a)}))


def h_dispute(a):
    return _jout(_post(f"/api/claims/{a.get('claim_id', '')}/dispute", {
        "reason": a.get("reason", ""), "by": _actor_arg(a, "by"),
        "workspace": _workspace_arg(a)}))


def h_supersede(a):
    return _jout(_post(f"/api/claims/{a.get('claim_id', '')}/supersede", {
        "new_claim_id": a.get("new_claim_id", ""),
        "workspace": _workspace_arg(a)}))


def h_promote(a):
    return _jout(_post("/api/promote", {
        "context_id": a.get("context_id", ""), "confidence": a.get("confidence", 0.9),
        "tags": a.get("tags", ""), "workspace": _workspace_arg(a)}))


def h_related(a):
    return _jout(_get("/api/related", _scope(a) | {"claim_id": a.get("claim_id", "")}))


def h_verify(a):
    params = {"id": a.get("claim_id", "")}
    workspace = _workspace_arg(a)
    if workspace:
        params["workspace"] = workspace
    return _jout(_get("/api/verify", params))


def h_next(a):
    return _jout(_get("/api/next", _scope(a) | {
        "agent": _actor_arg(a), "project": a.get("project", "")}))


def h_route(a):
    return _jout(_get("/api/route", _scope(a) | {
        "agent": _actor_arg(a), "prompt": a.get("prompt", ""),
        "project": a.get("project", "")}))


def h_models(a):
    return _jout(_get("/api/models", {"action": a.get("action", ""),
                                      "agent": _actor_arg(a) if a.get("agent") else "",
                                      "prompt": a.get("prompt", ""),
                                      "role": a.get("role", ""),
                                      "files": a.get("files", "")}))


def h_spec_create(a):
    return _jout(_post("/api/specs", {"title": a.get("title", ""),
                                      "spec": a.get("spec", ""),
                                      "project": a.get("project", ""),
                                      "phases": a.get("phases", ""),
                                      "workspace": _workspace_arg(a)}))


def h_mission_control_state(a):
    return _jout(_get("/api/mission-control/state", {"workspace": _workspace_arg(a)}))


def h_capabilities(a):
    return _jout(_get("/api/mission-control/capabilities", {"workspace": _workspace_arg(a)}))


HANDLERS = {
    "brain_bootstrap": h_bootstrap,
    "brain_workspaces": h_workspaces,
    "brain_post": h_post,
    "brain_read": h_read,
    "brain_recall": h_recall,
    "brain_claim": h_claim,
    "brain_start": h_start,
    "brain_update": h_update,
    "brain_reserve": h_reserve,
    "brain_end": h_end,
    "brain_sessions": h_sessions,
    "brain_check_files": h_check_files,
    "brain_wait": h_wait,
    "brain_whoami": h_whoami,
    "brain_doctor": h_doctor,
    "brain_elevate": h_elevate,
    "brain_review": h_review,
    "brain_dispute": h_dispute,
    "brain_supersede": h_supersede,
    "brain_promote": h_promote,
    "brain_related": h_related,
    "brain_verify": h_verify,
    "brain_next": h_next,
    "brain_route": h_route,
    "brain_models": h_models,
    "brain_spec_create": h_spec_create,
    "brain_task_create": h_task_create,
    "brain_move": h_move,
    "brain_tasks": h_tasks,
    "brain_specs": h_specs,
    "brain_dispatch": h_dispatch,
    "brain_auto_cycle": h_auto_cycle,
    "brain_runs": h_runs,
    "brain_squad": h_squad,
    "brain_role": h_role,
    "brain_status": h_status,
    "brain_sweep": h_sweep,
    "brain_brief": h_brief,
    "brain_mission_control_state": h_mission_control_state,
    "brain_capabilities": h_capabilities,
}

# ---- tool table (schemas mirror mcp/brain_mcp.py signatures) ---------------

STR = {"type": "string"}
INT = {"type": "integer"}
NUM = {"type": "number"}
BOOL = {"type": "boolean"}


def _s(props, required=()):
    return {"type": "object", "properties": props, "required": list(required),
            "additionalProperties": False}


TOOL_DEFS = [
    ("brain_bootstrap", "Read this first. Protocol, commands, and your workspace.",
     _s({"agent": STR, "workspace": STR})),
    ("brain_whoami", "What the brain thinks you are (agent + role), workspace, open session.",
     _s({"agent": STR, "workspace": STR})),
    ("brain_doctor", "Diagnose the installation: index, git, agent CLIs, MCP configs, daemon.",
     _s({})),
    ("brain_workspaces", "List workspaces, or add/bind/remove one (write actions "
     "carry name/path).",
     _s({"action": STR, "name": STR, "path": STR, "description": STR, "default": BOOL})),
    ("brain_start", "Open a session and lease the files you are about to touch.",
     _s({"agent": STR, "project": STR, "task": STR, "task_id": STR, "files": STR,
         "branch": STR, "worktree": STR, "lease_mins": INT, "workspace": STR,
         "force": BOOL}, ["agent"])),
    ("brain_update", "Record a progress milestone, or extend/replace your file leases.",
     _s({"session_id": STR, "progress": STR, "files": STR, "extend_lease_mins": INT,
         "workspace": STR}, ["session_id"])),
    ("brain_reserve", "Lease additional files mid-session, before you edit them.",
     _s({"session_id": STR, "files": STR, "lease_mins": INT, "workspace": STR},
        ["session_id", "files"])),
    ("brain_check_files", "Ask whether these files are free before you edit them.",
     _s({"files": STR}, ["files"])),
    ("brain_end", "Close your session, release leases and hand off explicitly.",
     _s({"session_id": STR, "summary": STR, "target_agent": STR, "next_steps": STR,
         "modified_files": STR, "test_status": STR, "workspace": STR}, ["session_id"])),
    ("brain_sessions", "Who is working on what right now, and which files they hold.",
     _s({"agent": STR, "project": STR, "active_only": BOOL, "workspace": STR,
         "all_workspaces": BOOL})),
    ("brain_post", "Post a note other agents can read immediately (to= is a mapping gap).",
     _s({"text": STR, "project": STR, "tags": STR, "topic": STR, "agent": STR,
         "to": STR, "workspace": STR}, ["text"])),
    ("brain_read", "Read recent context notes or topic messages, newest first.",
     _s({"query": STR, "project": STR, "agent": STR, "tag": STR, "topic": STR,
         "limit": INT, "workspace": STR, "all_workspaces": BOOL})),
    ("brain_wait", "Block until new context notes or topic messages arrive.",
     _s({"topic": STR, "agent": STR, "after": STR, "timeout": INT, "workspace": STR,
         "all_workspaces": BOOL})),
    ("brain_recall", "Search the knowledge base (BM25); maturity filter is a mapping gap.",
     _s({"query": STR, "tag": STR, "status": STR, "maturity": STR, "limit": INT,
         "include_withheld": BOOL, "workspace": STR, "all_workspaces": BOOL})),
    ("brain_claim", "Record a durable fact others can rely on (maturity is a mapping gap).",
     _s({"text": STR, "source": STR, "tags": STR, "confidence": NUM, "maturity": STR,
         "scope": STR, "workspace": STR}, ["text"])),
    ("brain_elevate", "Elevate a claim along the maturity ladder.",
     _s({"claim_id": STR, "maturity": STR, "note": STR}, ["claim_id"])),
    ("brain_review", "Mark a claim as verified now.",
     _s({"claim_id": STR, "note": STR}, ["claim_id"])),
    ("brain_dispute", "Keep a claim's evidence but stop trusting it.",
     _s({"claim_id": STR, "reason": STR, "by": STR}, ["claim_id"])),
    ("brain_supersede", "Replace a claim with a newer one, linking both directions.",
     _s({"claim_id": STR, "new_claim_id": STR}, ["claim_id", "new_claim_id"])),
    ("brain_promote", "Promote a context note into a durable claim.",
     _s({"context_id": STR, "confidence": NUM, "tags": STR}, ["context_id"])),
    ("brain_related", "Claims linked to this one by tag, wikilink or supersede chain.",
     _s({"claim_id": STR}, ["claim_id"])),
    ("brain_verify", "Check schema, chains, wikilinks and frontmatter round-trip.",
     _s({"claim_id": STR})),
    ("brain_task_create", "Add a card to the board in [backlog].",
     _s({"title": STR, "project": STR, "spec_id": STR, "agent": STR, "phase": STR,
         "files": STR, "workspace": STR}, ["title"])),
    ("brain_move", "Advance a card: backlog -> planning -> running -> review -> done.",
     _s({"task_id": STR, "status": STR, "agent": STR, "notes": STR, "tests": STR,
         "workspace": STR}, ["task_id", "status"])),
    ("brain_tasks", "The board, grouped by column (agent filter applied client-side).",
     _s({"project": STR, "status": STR, "agent": STR, "workspace": STR,
         "all_workspaces": BOOL})),
    ("brain_next", "The next actionable step for you right now.",
     _s({"agent": STR, "project": STR, "workspace": STR}, ["agent"])),
    ("brain_spec_create", "Write the upstream spec before code is touched.",
     _s({"title": STR, "spec": STR, "project": STR, "phases": STR, "workspace": STR},
        ["title", "spec"])),
    ("brain_specs", "List specs and their phases.",
     _s({"project": STR, "workspace": STR, "all_workspaces": BOOL})),
    ("brain_dispatch", "Run the assigned agent CLI on a card (wait= is a mapping gap).",
     _s({"task_id": STR, "agent": STR, "open_tab": BOOL, "workspace": STR,
         "wait": BOOL}, ["task_id"])),
    ("brain_auto_cycle", "Dispatch the next actionable card exactly once.",
     _s({"project": STR, "workspace": STR, "open_tab": BOOL})),
    ("brain_route", "Decide lightweight vs full planner pipeline.",
     _s({"agent": STR, "prompt": STR, "project": STR, "workspace": STR},
        ["agent", "prompt"])),
    ("brain_runs", "Dispatch history with real exit codes.",
     _s({"limit": INT, "workspace": STR})),
    ("brain_squad", "View or manage the workspace agent squad (init action is a gap).",
     _s({"action": STR, "role": STR, "agent": STR, "name": STR, "reason": STR,
         "force": BOOL, "workspace": STR})),
    ("brain_role", "Inspect or negotiate agent roles (reason= is a mapping gap).",
     _s({"action": STR, "role": STR, "agent": STR, "reason": STR, "force": BOOL,
         "workspace": STR})),
    ("brain_models", "Discover available AI models or get a recommendation.",
     _s({"action": STR, "agent": STR, "prompt": STR, "role": STR, "files": STR})),
    ("brain_status", "Vault health: claims, board, live sessions, leases, L0 budget.",
     _s({"workspace": STR})),
    ("brain_sweep", "Housekeeping: close abandoned sessions, archive old notes, flag claims.",
     _s({"commit": BOOL})),
    ("brain_brief", "The compact brief for your workspace.",
     _s({"workspace": STR})),
    ("brain_mission_control_state", "Mission Control state projection: tasks, agents, executors, capabilities.",
     _s({"workspace": STR})),
    ("brain_capabilities", "Capability advertisement matrix for executors and UI surfaces.",
     _s({"workspace": STR})),
]

TOOLS = [{
    "name": name,
    "description": desc,
    "inputSchema": schema,
} for name, desc, schema in TOOL_DEFS]


def visible_tools():
    policy = _session_policy()
    allowed = policy.get("allowed_tools")
    if policy.get("kind") != "session":
        return list(TOOLS)
    visible = set(allowed)
    return [tool for tool in TOOLS if tool["name"] in visible]


def _resource_list():
    return [{"uri": uri, "name": uri.rsplit("/", 1)[-1],
             "mimeType": mime, "description": description,
             "_meta": {"ttlMs": ttl_ms}}
            for uri, mime, ttl_ms, description in FIXED_RESOURCES]


def _resource_read(uri):
    resource = next((item for item in FIXED_RESOURCES if item[0] == uri), None)
    if resource is None:
        raise KeyError(f"unknown resource URI: {uri}")
    rel = uri[len("brain://"):]
    path = "/api/resources/" + urllib.parse.quote(rel, safe="/")
    payload = _get(path)
    text = payload if isinstance(payload, str) else json.dumps(
        payload, ensure_ascii=False, indent=2)
    return {"contents": [{"uri": uri, "mimeType": resource[1], "text": text}]}


def call_tool(name, args):
    handler = HANDLERS.get(name)
    if handler is None:
        raise GapError(f"unknown tool: {name}")
    policy = _session_policy()
    allowed = policy.get("allowed_tools")
    if policy.get("kind") == "session" and name not in allowed:
        raise GapError(f"ROLE GATE: role {policy.get('role')} cannot call {name}")
    return handler(args or {})


# ---- MCP stdio JSON-RPC loop -----------------------------------------------

def handle(msg):
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        asked = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL_VERSION
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": asked,
            "capabilities": {"tools": {"listChanged": False},
                             "resources": {"subscribe": False,
                                           "listChanged": False}},
            "serverInfo": {"name": "second-brain-http", "version": "1.0"}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        try:
            tools = visible_tools()
            return {"jsonrpc": "2.0", "id": mid, "result": {"tools": tools}}
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32002, "message": str(exc)}}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": mid,
                "result": {"resources": _resource_list()}}
    if method == "resources/read":
        params = msg.get("params") or {}
        try:
            result = _resource_read(str(params.get("uri") or ""))
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32002, "message": str(exc)}}
    if method == "tools/call":
        params = msg.get("params") or {}
        try:
            text = call_tool(params.get("name", ""), params.get("arguments"))
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        except (GapError, RuntimeError) as exc:
            result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        except Exception as exc:  # never kill the MCP session
            result = {"content": [{"type": "text",
                                   "text": f"ERROR: {type(exc).__name__}: {exc}"}],
                      "isError": True}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    if mid is not None:
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": f"method not found: {method}"}}
    return None  # notifications get no reply


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # JSON-RPC must survive any code page
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        reply = handle(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
