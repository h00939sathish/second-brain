"""Loopback latency and cache-safety checks for the native MCP endpoint."""

from __future__ import annotations

import http.client as http_client
import gc
import json
import math
import os
import threading
import time
from pathlib import Path

import pytest

import tests.harness as h  # Import first: it redirects the vault before brain modules.
from brain import (attest, board, const, coordination, grants, http, knowledge,
                   store, workspaces as ws_mod)


@pytest.fixture
def loopback(tmp_path, monkeypatch):
    """A fully isolated vault and a live HTTP server on an ephemeral loopback port."""
    monkeypatch.setenv("SECOND_BRAIN_VAULT", str(tmp_path))
    monkeypatch.setenv("BRAIN_AGENT", "opencode")
    monkeypatch.delenv("BRAIN_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("BRAIN_EXECUTION_MODE", raising=False)
    ws_mod._CACHE.clear()
    http.Handler._mc_cache = {}
    h.run("init")
    slug = "latency-bench"
    workspace_path = tmp_path / "projects" / slug
    workspace_path.mkdir(parents=True, exist_ok=True)
    slug = ws_mod.register(slug, path=str(workspace_path), description="latency fixture")
    ws_mod.ensure_workspace_dirs(slug)
    cfg = store.config()
    cfg.setdefault("vcs", {})["auto_commit"] = False
    store.save_config(cfg)

    spec = board.create_spec("Benchmark spec", "Seeded specification.", workspace=slug)
    task = board.create_task("Benchmark seed", workspace=slug, spec_id=spec["id"],
                             agent="opencode", status="running")
    knowledge.add("Seed claim for the benchmark.", workspace=slug, source="benchmark")
    session = coordination.start(agent="opencode", workspace=slug,
                                 task_id=task["id"], task="Benchmark seed",
                                 files=["brain/http.py"], move_card=False)
    ok, grant = grants.mint_session_grant(
        "opencode", "builder", workspace=slug, task_id=task["id"],
        session_id=session["id"], ttl_seconds=3600)
    assert ok, grant

    server = h.TrackedHTTPServer(("127.0.0.1", 0), http.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    conn = http_client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    state = {
        "vault": tmp_path,
        "workspace": slug,
        "task_id": task["id"],
        "spec_id": spec["id"],
        "session_id": session["id"],
        "token": grant["token"],
        "conn": conn,
        "server": server,
    }
    try:
        yield state
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        h.drain(server)


def _request(conn, method, path, token="", payload=None):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=body, headers=headers)
    response = conn.getresponse()
    raw = response.read()
    content_type = response.getheader("Content-Type", "")
    if "json" in content_type:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    else:
        parsed = raw.decode("utf-8")
    return response.status, parsed, response.getheader("Content-Length")


def _rpc(env, message, token=None):
    status, body, _ = _request(
        env["conn"], "POST", "/mcp", token or env["token"], message)
    assert status == 200, body
    return body


def _read_resource(env, uri):
    response = _rpc(env, {"jsonrpc": "2.0", "id": 1, "method": "resources/read",
                          "params": {"uri": uri}})
    result = response.get("result", {})
    assert result.get("contents"), response
    return result["contents"][0].get("text", "")


def _tool(env, name, arguments=None):
    response = _rpc(env, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": name, "arguments": arguments or {}}})
    result = response.get("result", {})
    assert not result.get("isError"), result
    return result


def test_persisted_secret_hot_cache_avoids_resealing_and_reloading(loopback, monkeypatch):
    value = http.ensure_token()
    path = Path(loopback["vault"]) / ".trust" / http.TOKEN_NAME

    def forbidden(*_args, **_kwargs):
        raise AssertionError("warm secret cache performed disk/seal work")

    monkeypatch.setattr(http, "seal_private", forbidden)
    monkeypatch.setattr(Path, "read_text", forbidden)
    assert http._persisted_secret(http.TOKEN_NAME) == value


def test_persisted_secret_cache_is_scoped_to_resolved_vault_path(loopback, monkeypatch, tmp_path):
    original = http.ensure_token()
    other_vault = tmp_path / "other-vault"
    other_vault.mkdir()
    (other_vault / ".trust").mkdir()
    (other_vault / ".trust" / http.TOKEN_NAME).write_text("different-token\n", encoding="utf-8")
    monkeypatch.setenv("SECOND_BRAIN_VAULT", str(other_vault))
    assert http.ensure_token() == "different-token"
    monkeypatch.setenv("SECOND_BRAIN_VAULT", str(loopback["vault"]))
    assert http.ensure_token() == original


def test_session_grant_cache_rechecks_digest_and_revocation(loopback, monkeypatch):
    token = loopback["token"]
    assert grants.verify_session_token(token)[0]
    verify = attest.verify

    def unexpected_attestation(*_args, **_kwargs):
        raise AssertionError("verified warm grant was re-attested")

    monkeypatch.setattr(attest, "verify", unexpected_attestation)
    grant_id, secret = grants.parse_session_token(token)
    assert grants.verify_session_token(token)[0]
    assert not grants.verify_session_token(f"{grants.SESSION_TOKEN_PREFIX}{grant_id}.tampered-{secret}")[0]
    monkeypatch.setattr(attest, "verify", verify)

    assert grants.revoke_session_grant(grant_id, reason="benchmark test")[0]
    assert not grants.verify_session_token(token)[0]


def test_delete_mcp_revokes_warm_session_token(loopback):
    assert grants.verify_session_token(loopback["token"])[0]
    status, _, length = _request(loopback["conn"], "DELETE", "/mcp", loopback["token"])
    assert status == 204
    assert length == "0"
    status, body, _ = _request(loopback["conn"], "POST", "/mcp", loopback["token"],
                               {"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert status == 401, body


def test_session_brief_formats_auth_and_bounds(loopback):
    assert all("brain_brief" in const.ROLE_TOOL_ALLOWLIST[role] for role in const.ROLES)
    for fmt in ("claude", "codex", "antigravity", "plain"):
        status, body, length = _request(
            loopback["conn"], "GET", f"/api/session/brief?format={fmt}", loopback["token"])
        assert status == 200, body
        if fmt in ("claude", "codex"):
            brief = body["hookSpecificOutput"]["additionalContext"]
        elif fmt == "antigravity":
            brief = body["systemMessage"]
        else:
            brief = body
        assert len(brief) <= 550
        assert len(brief.splitlines()) <= 6
        assert "builder" in brief and "opencode" in brief
        assert loopback["workspace"] in brief and loopback["task_id"] in brief
        assert "brain/http.py" in brief
        assert "READ-ONLY" in brief
        if fmt == "plain":
            assert length == str(len(brief.encode("utf-8")))

    status, body, _ = _request(loopback["conn"], "GET", "/api/session/brief?format=bad",
                               loopback["token"])
    assert status == 400, body
    status, body, _ = _request(loopback["conn"], "GET", "/api/session/brief")
    assert status == 401, body
    status, body, _ = _request(loopback["conn"], "GET", "/api/session/brief",
                               "invalid-token")
    assert status == 401, body


def test_session_grant_cache_invalidates_when_record_changes(loopback):
    token = loopback["token"]
    assert grants.verify_session_token(token)[0]
    grant_id, _ = grants.parse_session_token(token)
    path = grants.grants_dir() / f"{grant_id}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record.pop("attestation", None)
    record["expires"] = grants._plus(grants._stamp(), -60)
    path.write_text(json.dumps(attest.sign(record), indent=2), encoding="utf-8")
    assert not grants.verify_session_token(token)[0]


def test_mcp_resource_cache_hits_and_mutating_task_invalidates(loopback, monkeypatch):
    original = board.list_tasks
    calls = 0

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(board, "list_tasks", counted)
    before = _read_resource(loopback, "brain://workspace/board.md")
    first_count = calls
    assert first_count > 0
    assert _read_resource(loopback, "brain://workspace/board.md") == before
    assert calls == first_count

    _tool(loopback, "brain_task_create", {"title": "Cache invalidation sentinel"})
    after = _read_resource(loopback, "brain://workspace/board.md")
    assert "Cache invalidation sentinel" in after
    assert calls > first_count


def test_direct_session_and_task_updated_timestamps_change_resource_cache_key(loopback):
    first = _read_resource(loopback, "brain://session/whoami.json")
    first_task = _read_resource(loopback, "brain://session/work/task.md")
    first_leases = _read_resource(loopback, "brain://session/work/leases.txt")
    assert "Benchmark seed" in first_task
    found = board.get_task(loopback["task_id"], loopback["workspace"])
    task_record = found[1]
    task_record["fm"]["title"] = "Direct vault task update sentinel"
    task_record["fm"]["updated"] = "2099-01-01T00:00:00Z"
    task_record["body"] = "# Direct vault task update sentinel\n"
    store.update_record("tasks", task_record, workspace=loopback["workspace"])
    second = _read_resource(loopback, "brain://session/whoami.json")
    assert first == second  # whoami's payload does not expose task title
    task_md = _read_resource(loopback, "brain://session/work/task.md")
    assert "Direct vault task update sentinel" in task_md

    _, session_record = coordination.get(loopback["session_id"], loopback["workspace"])
    session_record["fm"]["files"] = ["directly-added.py"]
    session_record["fm"]["updated"] = "2099-01-01T00:00:00Z"
    store.update_record("sessions", session_record, workspace=loopback["workspace"])
    leases = _read_resource(loopback, "brain://session/work/leases.txt")
    assert leases != first_leases and "directly-added.py" in leases


def test_session_update_hot_cache_reloads_direct_file_changes(loopback):
    _tool(loopback, "brain_update", {"session_id": loopback["session_id"],
                                      "progress": "warm session record cache"})
    _, session_record = coordination.get(loopback["session_id"], loopback["workspace"])
    session_record["fm"]["updated"] = "2099-01-01T00:00:00Z"
    session_record["body"] += "\nDirect vault session edit sentinel\n"
    store.update_record("sessions", session_record, workspace=loopback["workspace"])
    _tool(loopback, "brain_update", {"session_id": loopback["session_id"],
                                      "progress": "after direct edit"})
    _, updated = coordination.get(loopback["session_id"], loopback["workspace"])
    assert "Direct vault session edit sentinel" in updated["body"]
    assert "after direct edit" in updated["body"]


def _percentile(samples, fraction):
    ordered = sorted(samples)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def _measure(operation, warmups=3, iterations=50):
    for _ in range(warmups):
        operation()
    samples = []
    for _ in range(iterations):
        started = time.perf_counter_ns()
        operation()
        samples.append((time.perf_counter_ns() - started) / 1_000_000)
    return _percentile(samples, 0.50), _percentile(samples, 0.95)


def test_loopback_mcp_latency_targets(loopback):
    env = loopback
    counter = iter(range(1000))

    def rpc(method, params=None):
        return _rpc(env, {"jsonrpc": "2.0", "id": next(counter), "method": method,
                          **({"params": params} if params is not None else {})})

    operations = {
        "ping": lambda: rpc("ping"),
        "tools/list": lambda: rpc("tools/list"),
        "resources/list": lambda: rpc("resources/list"),
        "brief": lambda: _request(env["conn"], "GET", "/api/session/brief?format=claude",
                                  env["token"]),
        "resource BRIEF.md": lambda: rpc("resources/read", {
            "uri": "brain://session/BRIEF.md"}),
        "resource whoami.json": lambda: rpc("resources/read", {
            "uri": "brain://session/whoami.json"}),
        "resource board.md": lambda: rpc("resources/read", {
            "uri": "brain://workspace/board.md"}),
        "brain_whoami": lambda: rpc("tools/call", {"name": "brain_whoami", "arguments": {}}),
        "brain_tasks": lambda: rpc("tools/call", {"name": "brain_tasks", "arguments": {}}),
        "brain_post": lambda: rpc("tools/call", {"name": "brain_post", "arguments": {
            "text": "latency benchmark note"}}),
        "brain_update": lambda: rpc("tools/call", {"name": "brain_update", "arguments": {
            "session_id": env["session_id"], "progress": "latency benchmark update"}}),
    }
    targets = {
        "ping": (5, 15), "tools/list": (5, 15), "resources/list": (5, 15),
        "brief": (10, 25),
        "resource BRIEF.md": (15, 40), "resource whoami.json": (15, 40),
        "resource board.md": (15, 40),
        "brain_whoami": (20, 60), "brain_tasks": (20, 60),
        "brain_post": (40, 120), "brain_update": (40, 120),
    }
    metrics = {}
    failures = []
    gc.collect()
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        for name, operation in operations.items():
            p50, p95 = _measure(operation)
            metrics[name] = (p50, p95)
            max_p50, max_p95 = targets[name]
            if p50 >= max_p50 or p95 >= max_p95:
                failures.append(
                    f"{name}: p50={p50:.3f}ms (target <{max_p50}), "
                    f"p95={p95:.3f}ms (target <{max_p95})")
    finally:
        if gc_was_enabled:
            gc.enable()
    print("MCP latency p50/p95 (ms): " + "; ".join(
        f"{name}={p50:.3f}/{p95:.3f}" for name, (p50, p95) in metrics.items()))
    assert not failures, "\n".join(failures)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v", "-s"]))
