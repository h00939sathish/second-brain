# -*- coding: utf-8 -*-
"""In-process JSON-RPC dispatcher for the native Streamable HTTP endpoint."""

import json
import time
from urllib.parse import quote

from . import board, const, workspaces as ws_mod
from .errors import (BrainError, DeliberationGate, LeaseConflict, NotFound,
                     ReviewGate)
from .mcp_schema import BOOL, INT, NUM, STR, TOOL_DEFS, TOOLS, _s


TOOL_NAMES = frozenset(name for name, *_ in TOOL_DEFS)
_MUTATION_METHODS = frozenset({"POST"})


def _text(value):
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2)


def _error_result(message):
    return {"content": [{"type": "text", "text": str(message)}], "isError": True}


def _workspace(args, principal, allow_empty=True):
    if "workspace" in args and args.get("workspace") is not None:
        return str(args.get("workspace") or "")
    if principal.get("kind") == "session":
        return str(principal.get("workspace") or "")
    return "" if allow_empty else ws_mod.default_workspace()


def _actor(args, principal, field="agent"):
    requested = str(args.get(field) or "").strip()
    if requested:
        return requested
    if principal.get("kind") == "session":
        return str(principal.get("seat") or "")
    return board.seat() or "operator"


def _scope(args, principal):
    workspace = _workspace(args, principal, allow_empty=False)
    params = {"workspace": workspace}
    if args.get("all_workspaces") or args.get("all"):
        params["all"] = True
    return params


def _segment(value):
    return quote(str(value or ""), safe="")


def _request_for_tool(name, args, principal):
    """Map MCP tool arguments to the same REST route consumed by the shim."""
    ws = _workspace(args, principal)
    scoped = _scope(args, principal)
    actor = _actor(args, principal)
    get = lambda path, params=None: ("GET", path, params or {}, {})
    post = lambda path, body: ("POST", path, {}, body)

    if name == "brain_bootstrap":
        return get("/agent/bootstrap", {"agent": actor, "workspace": ws})
    if name == "brain_whoami":
        return get("/api/whoami", {"agent": actor, "workspace": ws})
    if name == "brain_doctor":
        return get("/api/doctor")
    if name == "brain_workspaces":
        action = args.get("action") or "list"
        if action == "list":
            return get("/api/workspaces")
        if action not in ("add", "bind", "remove"):
            raise BrainError(f"MAPPING GAP: brain_workspaces action '{action}' is unknown")
        return post("/api/workspaces", {
            "action": action, "name": args.get("name", ""),
            "path": args.get("path", ""),
            "description": args.get("description", ""),
            "default": bool(args.get("default")),
        })
    if name == "brain_start":
        return post("/api/sessions", {
            "agent": actor, "project": args.get("project", ""),
            "task": args.get("task", ""), "task_id": args.get("task_id", ""),
            "files": args.get("files", ""), "branch": args.get("branch", ""),
            "worktree": args.get("worktree", ""),
            "lease_mins": args.get("lease_mins", 0),
            "force": bool(args.get("force")), "workspace": ws,
        })
    if name == "brain_update":
        return post(f"/api/sessions/{_segment(args.get('session_id'))}/update", {
            "progress": args.get("progress", ""), "files": args.get("files", ""),
            "extend_lease_mins": args.get("extend_lease_mins", 0), "workspace": ws,
        })
    if name == "brain_reserve":
        return post(f"/api/sessions/{_segment(args.get('session_id'))}/reserve", {
            "files": args.get("files", ""), "lease_mins": args.get("lease_mins", 0),
            "force": bool(args.get("force")), "workspace": ws,
        })
    if name == "brain_end":
        return post(f"/api/sessions/{_segment(args.get('session_id'))}/end", {
            "summary": args.get("summary", ""),
            "target_agent": args.get("target_agent", ""),
            "next_steps": args.get("next_steps", ""),
            "modified_files": args.get("modified_files", ""),
            "test_status": args.get("test_status", ""), "workspace": ws,
        })
    if name == "brain_check_files":
        params = {"files": args.get("files", "")}
        if ws:
            params["workspace"] = ws
        if args.get("worktree"):
            params["worktree"] = args.get("worktree")
        return get("/api/check-files", params)
    if name == "brain_sessions":
        params = scoped | {"project": args.get("project", ""),
                           "active": args.get("active_only", False)}
        if args.get("agent"):
            params["agent"] = actor
        return get("/api/sessions", params)
    if name == "brain_post":
        if args.get("to"):
            raise BrainError("MAPPING GAP: attested direct-message routing is not exposed over HTTP")
        return post("/api/notes", {
            "text": args.get("text", ""), "project": args.get("project", ""),
            "tags": args.get("tags", ""), "topic": args.get("topic", ""),
            "agent": actor, "workspace": ws,
        })
    if name == "brain_read":
        params = scoped | {"q": args.get("query", ""),
                           "project": args.get("project", ""),
                           "topic": args.get("topic", ""),
                           "limit": args.get("limit", 0)}
        if args.get("agent"):
            params["agent"] = actor
        return get("/api/notes", params)
    if name == "brain_wait":
        params = scoped | {"topic": args.get("topic", ""), "limit": 50}
        if args.get("agent"):
            params["agent"] = actor
        return get("/api/notes", params)
    if name == "brain_recall":
        if args.get("maturity"):
            raise BrainError("MAPPING GAP: /api/recall has no 'maturity' parameter")
        if args.get("include_withheld"):
            raise BrainError("MAPPING GAP: /api/recall has no 'include_withheld' parameter")
        return get("/api/recall", scoped | {
            "q": args.get("query", ""), "tag": args.get("tag", ""),
            "status": args.get("status", ""), "limit": args.get("limit", 0),
        })
    if name == "brain_claim":
        if args.get("maturity"):
            raise BrainError("MAPPING GAP: /api/claims has no 'maturity' parameter")
        return post("/api/claims", {
            "text": args.get("text", ""), "source": args.get("source", ""),
            "tags": args.get("tags", ""), "confidence": args.get("confidence", 0.9),
            "scope": args.get("scope", ""), "workspace": ws,
        })
    if name in ("brain_elevate", "brain_review", "brain_dispute", "brain_supersede"):
        claim_id = _segment(args.get("claim_id"))
        if name == "brain_elevate":
            path, body = f"/api/claims/{claim_id}/elevate", {
                "maturity": args.get("maturity", "canonical"),
                "note": args.get("note", ""), "workspace": ws}
        elif name == "brain_review":
            path, body = f"/api/claims/{claim_id}/review", {
                "note": args.get("note", ""), "workspace": ws}
        elif name == "brain_dispute":
            path, body = f"/api/claims/{claim_id}/dispute", {
                "reason": args.get("reason", ""), "by": _actor(args, principal, "by"),
                "workspace": ws}
        else:
            path, body = f"/api/claims/{claim_id}/supersede", {
                "new_claim_id": args.get("new_claim_id", ""), "workspace": ws}
        return post(path, body)
    if name == "brain_promote":
        return post("/api/promote", {
            "context_id": args.get("context_id", ""),
            "confidence": args.get("confidence", 0.9), "tags": args.get("tags", ""),
            "workspace": ws,
        })
    if name == "brain_related":
        return get("/api/related", scoped | {"claim_id": args.get("claim_id", "")})
    if name == "brain_verify":
        params = {"id": args.get("claim_id", "")}
        if ws:
            params["workspace"] = ws
        return get("/api/verify", params)
    if name == "brain_task_create":
        agent = args.get("agent", "") if principal.get("kind") == "session" else actor
        return post("/api/tasks", {
            "title": args.get("title", ""), "project": args.get("project", ""),
            "spec_id": args.get("spec_id", ""), "agent": agent,
            "phase": args.get("phase", ""), "files": args.get("files", ""),
            "workspace": ws,
        })
    if name == "brain_move":
        role = principal.get("role")
        if principal.get("kind") == "session" and role in ("planner", "orchestrator"):
            agent = args.get("agent", "")
        else:
            agent = actor
        body = {"status": args.get("status", ""), "agent": agent,
                "notes": args.get("notes", ""), "tests": args.get("tests", ""),
                "workspace": ws}
        if "force" in args:
            body["force"] = bool(args.get("force"))
        return post(f"/api/tasks/{_segment(args.get('task_id'))}/move", body)
    if name == "brain_tasks":
        params = scoped | {"project": args.get("project", ""),
                           "status": args.get("status", "")}
        if args.get("agent"):
            params["agent"] = actor
        return get("/api/tasks", params)
    if name == "brain_specs":
        return get("/api/specs", scoped | {"project": args.get("project", "")})
    if name == "brain_next":
        return get("/api/next", scoped | {"agent": actor,
                                           "project": args.get("project", "")})
    if name == "brain_spec_create":
        return post("/api/specs", {
            "title": args.get("title", ""), "spec": args.get("spec", ""),
            "project": args.get("project", ""), "phases": args.get("phases", ""),
            "workspace": ws,
        })
    if name == "brain_dispatch":
        if args.get("wait"):
            raise BrainError("MAPPING GAP: /api/dispatch does not support 'wait'")
        agent = args.get("agent", "") if principal.get("kind") == "session" else actor
        return post("/api/dispatch", {
            "task_id": args.get("task_id", ""), "agent": agent,
            "tab": args.get("open_tab", False), "workspace": ws,
        })
    if name == "brain_auto_cycle":
        return post("/api/auto-cycle", {
            "project": args.get("project", ""), "workspace": ws,
            "tab": args.get("open_tab", False),
        })
    if name == "brain_route":
        return get("/api/route", scoped | {"agent": actor,
                                            "prompt": args.get("prompt", ""),
                                            "project": args.get("project", "")})
    if name == "brain_runs":
        return get("/api/runs", {"workspace": ws})
    if name == "brain_squad":
        action = args.get("action") or "show"
        if args.get("name"):
            raise BrainError("MAPPING GAP: /api/squad has no 'name' parameter")
        if args.get("reason") and action == "claim":
            raise BrainError("MAPPING GAP: /api/squad/claim has no 'reason' parameter")
        scoped_ws = _workspace(args, principal, allow_empty=False)
        if action == "show":
            return get("/api/squad", {"workspace": scoped_ws})
        if action == "set":
            return post("/api/squad/role", {"role": args.get("role", ""),
                                             "agent": actor, "workspace": scoped_ws})
        if action == "claim":
            return post("/api/squad/claim", {"role": args.get("role", ""),
                                              "agent": actor, "workspace": scoped_ws})
        if action == "auto":
            return post("/api/squad/auto", {"workspace": scoped_ws,
                                             "force": args.get("force", False)})
        raise BrainError(f"MAPPING GAP: brain_squad action '{action}' has no REST mapping")
    if name == "brain_role":
        action = args.get("action") or "show"
        if args.get("reason"):
            raise BrainError("MAPPING GAP: /api/squad role endpoints have no 'reason' parameter")
        scoped_ws = _workspace(args, principal, allow_empty=False)
        if action == "show":
            return get("/api/seats", {"workspace": scoped_ws})
        if action == "claim":
            return post("/api/squad/role", {"role": args.get("role", ""),
                                             "agent": actor, "workspace": scoped_ws})
        if action == "auto":
            return post("/api/squad/auto", {"workspace": scoped_ws,
                                             "force": args.get("force", False)})
        raise BrainError(f"MAPPING GAP: brain_role action '{action}' is unknown")
    if name == "brain_models":
        params = {"action": args.get("action", ""),
                  "prompt": args.get("prompt", ""), "role": args.get("role", ""),
                  "files": args.get("files", "")}
        if args.get("agent"):
            params["agent"] = actor
        return get("/api/models", params)
    if name == "brain_status":
        if args.get("workspace"):
            raise BrainError("MAPPING GAP: /api/status is vault-wide only")
        return get("/api/status")
    if name == "brain_sweep":
        return post("/api/sweep", {"workspace": ws,
                                     "commit": args.get("commit", False)})
    if name == "brain_brief":
        return get("/api/brief", {"workspace": ws})
    if name == "brain_mission_control_state":
        return get("/api/mission-control/state", {"workspace": ws})
    if name == "brain_capabilities":
        return get("/api/mission-control/capabilities", {"workspace": ws})
    raise BrainError(f"ROLE GATE: unknown tool {name}")


def _tool_text(handler, name, args, principal, query, request=None):
    method, path, params, body = request or _request_for_tool(name, args, principal)
    if name == "brain_wait":
        return _wait_for_note(handler, args, principal, query,
                              path, params)
    status, payload = handler._mcp_invoke_api(method, path, params, body)
    if status >= 400:
        if isinstance(payload, dict):
            raise BrainError(str(payload.get("error") or payload))
        raise BrainError(str(payload))
    if name == "brain_tasks" and args.get("agent") and isinstance(payload, list):
        needle = _actor(args, principal).lower()
        payload = [task for task in payload
                   if needle == str(task.get("agent") or "").lower()
                   or needle == str((task.get("assignee") or {}).get("name") or "").lower()
                   or needle == str((task.get("assignee") or {}).get("code") or "").lower()]
    if name == "brain_runs" and args.get("limit") and isinstance(payload, list):
        payload = payload[:int(args["limit"])]
    return _text(payload)


def _wait_for_note(handler, args, principal, query, path, params):
    timeout = int(args.get("timeout") or 60)
    if timeout < 0:
        raise BrainError("timeout must be non-negative")
    after = str(args.get("after") or "")
    first_status, first = handler._mcp_invoke_api("GET", path, params, {})
    if first_status >= 400:
        raise BrainError(str(first.get("error", first)) if isinstance(first, dict) else str(first))
    baseline = {note.get("id") for note in first or [] if isinstance(note, dict)}
    deadline = time.monotonic() + timeout
    while True:
        status, notes = handler._mcp_invoke_api("GET", path, params, {})
        if status >= 400:
            raise BrainError(str(notes.get("error", notes)) if isinstance(notes, dict) else str(notes))
        for note in notes or []:
            if not isinstance(note, dict) or note.get("id") in baseline:
                continue
            if after and str(note.get("created", "")) <= after:
                continue
            return _text([note])
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _text({"status": "timeout", "waited_s": timeout,
                          "message": "no new context notes arrived before the deadline; poll again to keep waiting"})
        time.sleep(min(2, remaining))


def _resource_error(mid, message):
    return 200, {"jsonrpc": "2.0", "id": mid,
                 "error": {"code": -32002, "message": str(message)}}


def handle_rpc(handler, msg: dict, principal: dict, query: dict,
               mcpfs_client: bool = False) -> tuple[int, dict | None]:
    """Handle one MCP JSON-RPC request using the existing engine in-process."""
    if "id" not in msg:
        return 202, None
    mid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}
    if not isinstance(params, dict):
        params = {}

    def reply(result):
        return 200, {"jsonrpc": "2.0", "id": mid, "result": result}

    if method == "initialize":
        asked = params.get("protocolVersion") or "2024-11-05"
        return reply({
            "protocolVersion": asked,
            "capabilities": {"tools": {"listChanged": False},
                             "resources": {"subscribe": False,
                                           "listChanged": False}},
            "serverInfo": {"name": "second-brain-http", "version": "1.2"},
        })
    if method == "ping":
        return reply({})
    if method == "tools/list":
        if principal.get("kind") == "session":
            allowed = const.ROLE_TOOL_ALLOWLIST.get(principal.get("role"), frozenset())
            tools = [tool for tool in TOOLS if tool["name"] in allowed]
        else:
            tools = list(TOOLS)
        if mcpfs_client:
            tools = [tool for tool in tools
                     if tool["name"] not in const.MCPFS_BLOCKED_TOOLS]
        return reply({"tools": tools})
    if method == "resources/list":
        resources = [{"uri": uri, "name": uri.rsplit("/", 1)[-1],
                      "mimeType": mime, "description": description,
                      "_meta": {"ttlMs": ttl_ms}}
                     for uri, mime, ttl_ms, description in const.MCP_FIXED_RESOURCES]
        return reply({"resources": resources})
    if method == "resources/read":
        uri = str(params.get("uri") or "")
        if not uri.startswith("brain://"):
            return _resource_error(mid, "invalid resource URI")
        try:
            rel = uri[len("brain://"):]
            resource = next(item for item in const.MCP_FIXED_RESOURCES
                            if item[0] == uri)
            mime = resource[1]
            payload = handler._resource_payload(rel, principal, query)
            return reply({"contents": [{"uri": uri, "mimeType": mime,
                                        "text": _text(payload)}]})
        except StopIteration:
            return _resource_error(mid, f"resource {uri} not found")
        except NotFound as exc:
            return _resource_error(mid, exc)
        except Exception as exc:
            return _resource_error(mid, exc)
    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        if name not in TOOL_NAMES:
            return reply(_error_result(f"ROLE GATE: unknown tool {name}"))
        if (principal.get("kind") == "session"
                and name not in const.ROLE_TOOL_ALLOWLIST.get(principal.get("role"), ())):
            return reply(_error_result(
                f"ROLE GATE: role {principal.get('role')} cannot call {name}"))
        if mcpfs_client and name in const.MCPFS_BLOCKED_TOOLS:
            return reply(_error_result(f"ROLE GATE: {name} is unavailable to mcpfs clients"))
        try:
            method_name, path, rest_query, body = _request_for_tool(name, args, principal)
            if method_name in _MUTATION_METHODS:
                workspace = body.get("workspace") or rest_query.get("workspace", "")
                with handler._mutation_lock("POST", f"/mcp:{name}", workspace):
                    if principal.get("kind") == "session":
                        with board.seat_override(principal.get("seat", "")):
                            text = _tool_text(handler, name, args, principal, query,
                                              request=(method_name, path, rest_query, body))
                    else:
                        text = _tool_text(handler, name, args, principal, query,
                                          request=(method_name, path, rest_query, body))
            else:
                text = _tool_text(handler, name, args, principal, query,
                                  request=(method_name, path, rest_query, body))
            return reply({"content": [{"type": "text", "text": text}],
                          "isError": False})
        except (BrainError, ReviewGate, LeaseConflict, NotFound,
                DeliberationGate, TimeoutError) as exc:
            return reply(_error_result(exc))
        except Exception as exc:
            return reply(_error_result(f"{type(exc).__name__}: {exc}"))
    if method:
        return 200, {"jsonrpc": "2.0", "id": mid,
                     "error": {"code": -32601,
                               "message": f"method not found: {method}"}}
    return 200, {"jsonrpc": "2.0", "id": mid,
                 "error": {"code": -32600, "message": "invalid request"}}
