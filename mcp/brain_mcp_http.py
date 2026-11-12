#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP-over-HTTP proxy shim for the second-brain vault.

MCP stdio JSON-RPC front end that maps the mcp/brain_mcp.py tool surface onto
the one running brain.http engine (reads GET /api/*, writes POST with the
bearer token). No engine logic lives here; the shim never touches vault files.

Seat identity: the token's serving seat is the SERVER's BRAIN_AGENT, so every
write body that names an agent carries the calling seat (this process's
BRAIN_AGENT env, default qoder) — that is how a proxy write lands as the
caller, not the token seat. Proof lives in card t-20261112-eb8048.

Honesty rule: a tool whose behaviour has no REST endpoint stays in tools/list
but tools/call returns an explicit MAPPING GAP error — the shim never drops a
tool or fakes a response. Same for parameters the endpoint would silently
ignore on a write.

Spec: workspaces/second-brain/specs/spec-20261112-3a2314.md
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

VAULT = Path(os.environ.get("SECOND_BRAIN_VAULT") or Path(__file__).resolve().parent.parent)
PORT = int(os.environ.get("SECOND_BRAIN_PORT", "8000"))
BASE = f"http://127.0.0.1:{PORT}"
SEAT = os.environ.get("BRAIN_AGENT", "qoder")
PROTOCOL_VERSION = "2024-11-05"


class GapError(Exception):
    """A tool or parameter has no REST endpoint; it is reported, never faked."""


# ---- REST plumbing --------------------------------------------------------

def _token():
    # read at call time, never printed, never cached
    return (VAULT / ".trust" / "http-token").read_text(encoding="utf-8").strip()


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
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("error", detail)
        except ValueError:
            pass
        raise RuntimeError(f"HTTP {exc.code} from {path}: {detail}")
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
    if a.get("all_workspaces"):
        return {"all": True}
    return {"workspace": a.get("workspace") or default_workspace()}


def _agent_arg(a):
    # the calling seat, unless the caller explicitly named one
    return a.get("agent") or SEAT


def _refuse(param, endpoint):
    raise GapError(f"MAPPING GAP: {endpoint} has no '{param}' parameter; "
                   f"the shim refuses to silently drop it — see card "
                   f"t-20261112-eb8048")


# ---- tool handlers (mapped surface) ----------------------------------------

def h_bootstrap(a):
    return _jout(_get("/agent/bootstrap", {"agent": a.get("agent", ""),
                                           "workspace": a.get("workspace", "")},
                      raw=True))


def h_workspaces(a):
    action = a.get("action") or "list"
    if action != "list":
        raise GapError(f"MAPPING GAP: brain_workspaces action '{action}' has no "
                       f"write endpoint (no POST /api/workspaces); only 'list' "
                       f"maps to GET /api/workspaces")
    return _jout(_get("/api/workspaces"))


def h_post(a):
    if a.get("to"):
        raise GapError("MAPPING GAP: /api/notes has no 'to' parameter; attested "
                       "direct-message routing (brain_post to=) is not exposed "
                       "over HTTP")
    if a.get("agent") and a["agent"] != SEAT:
        raise GapError("MAPPING GAP: /api/notes forces the server's seat as the "
                       "note author and cannot carry a caller-named agent")
    return _jout(_post("/api/notes", {"text": a.get("text", ""),
                                      "project": a.get("project", ""),
                                      "tags": a.get("tags", ""),
                                      "topic": a.get("topic", ""),
                                      "workspace": a.get("workspace", "")}))


def h_read(a):
    params = _scope(a)
    params.update({"q": a.get("query", ""), "project": a.get("project", ""),
                   "agent": a.get("agent", ""), "topic": a.get("topic", ""),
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
                                       "workspace": a.get("workspace", "")}))


def h_task_create(a):
    return _jout(_post("/api/tasks", {"title": a.get("title", ""),
                                      "project": a.get("project", ""),
                                      "spec_id": a.get("spec_id", ""),
                                      "agent": _agent_arg(a),
                                      "phase": a.get("phase", ""),
                                      "files": a.get("files", ""),
                                      "workspace": a.get("workspace", "")}))


def h_move(a):
    return _jout(_post(f"/api/tasks/{a.get('task_id', '')}/move",
                       {"status": a.get("status", ""),
                        "agent": _agent_arg(a),
                        "notes": a.get("notes", ""),
                        "tests": a.get("tests", ""),
                        "workspace": a.get("workspace", "")}))


def h_tasks(a):
    data = _get("/api/tasks", _scope(a) | {"project": a.get("project", ""),
                                           "status": a.get("status", "")})
    if a.get("agent"):
        needle = a["agent"].lower()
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
    return _jout(_post("/api/dispatch", {"task_id": a.get("task_id", ""),
                                         "agent": _agent_arg(a),
                                         "tab": a.get("open_tab", False),
                                         "workspace": a.get("workspace", "")}))


def h_auto_cycle(a):
    return _jout(_post("/api/auto-cycle", {"project": a.get("project", ""),
                                           "workspace": a.get("workspace", ""),
                                           "tab": a.get("open_tab", False)}))


def h_runs(a):
    data = _get("/api/runs", {"workspace": a.get("workspace", "")})
    limit = a.get("limit", 0)
    return _jout(data[:limit] if limit else data)


def h_squad(a):
    action = a.get("action") or "show"
    ws = a.get("workspace") or default_workspace()
    if a.get("name"):
        _refuse("name", "/api/squad*")
    if a.get("reason") and action == "claim":
        _refuse("reason", "/api/squad/claim")
    if action == "show":
        return _jout(_get("/api/squad", {"workspace": ws}))
    if action == "set":
        return _jout(_post("/api/squad/role", {"role": a.get("role", ""),
                                               "agent": a.get("agent", ""),
                                               "workspace": ws}))
    if action == "claim":
        return _jout(_post("/api/squad/claim", {"role": a.get("role", ""),
                                                "agent": a.get("agent", ""),
                                                "workspace": ws}))
    if action == "auto":
        return _jout(_post("/api/squad/auto", {"workspace": ws,
                                               "force": a.get("force", False)}))
    raise GapError(f"MAPPING GAP: brain_squad action '{action}' (init) has no "
                   f"write endpoint that accepts a squad payload")


def h_role(a):
    action = a.get("action") or "show"
    ws = a.get("workspace") or default_workspace()
    if a.get("reason"):
        _refuse("reason", "/api/squad/role + /api/squad/auto")
    if action == "show":
        return _jout(_get("/api/seats", {"workspace": ws}))
    if action == "claim":
        return _jout(_post("/api/squad/role", {"role": a.get("role", ""),
                                               "agent": a.get("agent", ""),
                                               "workspace": ws}))
    if action == "auto":
        return _jout(_post("/api/squad/auto", {"workspace": ws,
                                               "force": a.get("force", False)}))
    raise GapError(f"MAPPING GAP: brain_role action '{action}' is unknown")


def h_status(a):
    if a.get("workspace"):
        _refuse("workspace", "/api/status (vault-wide only)")
    return _jout(_get("/api/status"))


def h_sweep(a):
    return _jout(_post("/api/sweep", {"workspace": a.get("workspace", ""),
                                      "commit": a.get("commit", False)}))


def h_brief(a):
    return _jout(_get("/api/brief", {"workspace": a.get("workspace", "")},
                      raw=True))


# ---- unmapped surface: reported, never faked -------------------------------

GAP_TOOLS = {
    "brain_whoami": "cli.cmd_whoami has no /api endpoint",
    "brain_doctor": "cli.cmd_doctor has no /api endpoint",
    "brain_start": "session creation has no endpoint (no POST /api/sessions)",
    "brain_update": "session progress / lease extension has no endpoint",
    "brain_reserve": "mid-session file leasing has no endpoint",
    "brain_check_files": "lease-free check has no endpoint (/api/leases only "
                         "lists held locks)",
    "brain_end": "session close + handoff has no endpoint",
    "brain_sessions": "session listing has no endpoint (/api/agents embeds "
                      "sessions in a different shape)",
    "brain_wait": "blocking wait has no endpoint",
    "brain_elevate": "claim maturity elevation has no endpoint",
    "brain_review": "claim review stamp has no endpoint",
    "brain_dispute": "claim dispute has no endpoint",
    "brain_supersede": "claim supersede chain has no endpoint",
    "brain_promote": "context-note promotion has no endpoint",
    "brain_related": "claim link graph has no endpoint",
    "brain_verify": "vault schema verify has no endpoint",
    "brain_next": "role-based next-step has no endpoint",
    "brain_spec_create": "spec creation has no endpoint (no POST /api/specs; "
                         "/api/goals is a different record type)",
    "brain_route": "route decision has no endpoint",
    "brain_models": "model discovery has no endpoint",
}

HANDLERS = {
    "brain_bootstrap": h_bootstrap,
    "brain_workspaces": h_workspaces,
    "brain_post": h_post,
    "brain_read": h_read,
    "brain_recall": h_recall,
    "brain_claim": h_claim,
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
    ("brain_workspaces", "List workspaces (list only; add/bind/remove is a mapping gap).",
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
]

TOOLS = [{
    "name": name,
    "description": desc + (f" [mapping gap: {GAP_TOOLS[name]}]" if name in GAP_TOOLS else ""),
    "inputSchema": schema,
} for name, desc, schema in TOOL_DEFS]


def call_tool(name, args):
    if name in GAP_TOOLS:
        raise GapError(f"MAPPING GAP: '{name}' has no brain.http endpoint "
                       f"({GAP_TOOLS[name]}). The shim reports the gap instead "
                       f"of dropping or faking the tool — see card "
                       f"t-20261112-eb8048 / spec-20261112-3a2314.")
    handler = HANDLERS.get(name)
    if handler is None:
        raise GapError(f"unknown tool: {name}")
    return handler(args or {})


# ---- MCP stdio JSON-RPC loop -----------------------------------------------

def handle(msg):
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        asked = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL_VERSION
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": asked,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "second-brain-http", "version": "1.0"}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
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
