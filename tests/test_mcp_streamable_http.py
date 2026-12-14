# -*- coding: utf-8 -*-
"""Native Streamable HTTP transport for the in-process MCP adapter."""

import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

import tests.harness as h  # must redirect vault before brain imports
from brain import board, coordination, grants, http, paths, store
from brain.mcp_schema import TOOL_DEFS


class TestMcpStreamableHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = h.TrackedHTTPServer(("127.0.0.1", 0), http.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        h.reset_vault()
        self.workspace = h.fresh_workspace("streamable")
        self.other_workspace = h.fresh_workspace("streamable-other")
        self.operator_token = http.ensure_token()
        self.builder_token, self.builder_grant = self._grant("opencode", "builder")
        self.reviewer_token, self.reviewer_grant = self._grant("agy", "reviewer")

    def tearDown(self):
        h.drain(self.server)

    def _grant(self, seat, role, workspace=None, task_id="t-20261214-mcp01",
               session_id=""):
        ok, payload = grants.mint_session_grant(
            seat, role, workspace or self.workspace, task_id, session_id=session_id)
        self.assertTrue(ok, payload)
        return payload["token"], payload["grant"]["grant_id"]

    def _url(self, path):
        return f"http://127.0.0.1:{self.server.server_address[1]}{path}"

    def _request(self, path, method="POST", payload=None, token=None,
                 cookie=None, origin=None, host=None, extra_headers=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if cookie is not None:
            headers["Cookie"] = cookie
        if origin is not None:
            headers["Origin"] = origin
        if host is not None:
            headers["Host"] = host
        headers.update(extra_headers or {})
        req = urllib.request.Request(self._url(path), data=data, method=method,
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=3) as response:
                raw = response.read().decode("utf-8")
                try:
                    body = json.loads(raw) if raw else None
                except json.JSONDecodeError:
                    body = raw
                return response.status, dict(response.headers), body
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            try:
                body = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                body = raw
            finally:
                headers_out = dict(exc.headers)
                status = exc.code
                exc.close()
            return status, headers_out, body

    def _rpc(self, message, token=None, path="/mcp", **kwargs):
        return self._request(path, payload=message, token=token, **kwargs)

    def _result(self, response):
        self.assertEqual(200, response[0], response[2])
        return response[2]["result"]

    def _write_record(self, kind, record_id, fields, body="# record"):
        values = dict(fields)
        values.setdefault("id", record_id)
        return store.write_record(kind, values, body, workspace=fields["workspace"],
                                  validate_schema=False, reindex=False)

    def test_mcp_requires_bearer_and_ignores_dashboard_cookie(self):
        cookie = f"{http.SESSION_COOKIE}={http.session_value()}"
        for method in ("POST", "DELETE"):
            self.assertEqual(401, self._request(
                "/mcp", method=method, payload={} if method == "POST" else None)[0])
            self.assertEqual(401, self._request(
                "/mcp", method=method, payload={} if method == "POST" else None,
                cookie=cookie)[0])
        self.assertEqual(401, self._request("/mcp", method="GET")[0])
        self.assertEqual(401, self._request("/mcp", method="GET", cookie=cookie)[0])
        response = self._rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": "brain_review", "arguments": {
                                  "claim_id": "missing"}}}, self.builder_token,
                             cookie=cookie, origin="http://127.0.0.1:3000")
        self.assertTrue(response[2]["result"]["isError"])
        self.assertIn("ROLE GATE", response[2]["result"]["content"][0]["text"])

    def test_origin_host_and_get_method_gates(self):
        self.assertEqual(403, self._rpc({"jsonrpc": "2.0", "id": 1,
                                        "method": "ping"}, self.operator_token,
                                       origin="https://evil.example")[0])
        self.assertEqual(403, self._rpc({"jsonrpc": "2.0", "id": 1,
                                        "method": "ping"}, self.operator_token,
                                       host="evil.example")[0])
        with mock.patch.dict("os.environ", {"BRAIN_HTTP_ALLOWED_HOSTS": "trusted.example"}):
            self.assertEqual(200, self._rpc({"jsonrpc": "2.0", "id": 2,
                                             "method": "ping"}, self.operator_token,
                                            host="trusted.example:9123")[0])
        status, headers, _ = self._request("/mcp", method="GET",
                                            token=self.operator_token)
        self.assertEqual(405, status)
        self.assertEqual("POST, DELETE, OPTIONS", headers.get("Allow"))

    def test_initialize_ping_and_notifications(self):
        status, headers, body = self._rpc({"jsonrpc": "2.0", "id": 1,
                                          "method": "initialize",
                                          "params": {"protocolVersion": "2025-03-26"}},
                                         self.builder_token)
        self.assertEqual(200, status)
        self.assertEqual(self.builder_grant, headers.get("Mcp-Session-Id"))
        self.assertEqual("2025-03-26", body["result"]["protocolVersion"])
        self.assertEqual("second-brain-http", body["result"]["serverInfo"]["name"])
        self.assertEqual(200, self._rpc({"jsonrpc": "2.0", "id": 2,
                                         "method": "ping"}, self.builder_token)[0])
        status, _, body = self._rpc({"jsonrpc": "2.0",
                                     "method": "notifications/initialized"},
                                    self.builder_token)
        self.assertEqual(202, status)
        self.assertIsNone(body)

    def test_tools_list_role_filtering_and_mcpfs_blocklist(self):
        builder = {item["name"] for item in self._result(self._rpc(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            self.builder_token))["tools"]}
        reviewer = {item["name"] for item in self._result(self._rpc(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            self.reviewer_token))["tools"]}
        operator = {item["name"] for item in self._result(self._rpc(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            self.operator_token))["tools"]}
        self.assertIn("brain_claim", builder)
        self.assertNotIn("brain_review", builder)
        self.assertIn("brain_review", reviewer)
        self.assertNotIn("brain_claim", reviewer)
        self.assertEqual({name for name, *_ in TOOL_DEFS}, operator)
        for options in ({"path": "/mcp?client=mcpfs"},
                        {"extra_headers": {"X-MCP-Client": "mcpfs"}}):
            listed = self._result(self._rpc({"jsonrpc": "2.0", "id": 4,
                                             "method": "tools/list"},
                                            self.operator_token, **options))["tools"]
            self.assertNotIn("brain_wait", {tool["name"] for tool in listed})

    def test_resources_list_read_ndjson_and_unknown_uri(self):
        from brain import knowledge
        knowledge.add("streamable claim", workspace=self.workspace,
                      source="tests/test_mcp_streamable_http.py")
        resources = self._result(self._rpc({"jsonrpc": "2.0", "id": 1,
                                            "method": "resources/list"},
                                           self.builder_token))["resources"]
        self.assertEqual(8, len(resources))
        self.assertTrue(all("ttlMs" in resource["_meta"] for resource in resources))
        uri = "brain://workspace/claims.jsonl"
        result = self._result(self._rpc({"jsonrpc": "2.0", "id": 2,
                                         "method": "resources/read",
                                         "params": {"uri": uri}}, self.builder_token))
        lines = result["contents"][0]["text"].splitlines()
        self.assertTrue(lines)
        self.assertTrue(all(isinstance(json.loads(line), dict) for line in lines))
        unknown = self._rpc({"jsonrpc": "2.0", "id": 3,
                             "method": "resources/read",
                             "params": {"uri": "brain://unknown"}},
                            self.builder_token)[2]
        self.assertEqual(-32002, unknown.get("error", {}).get("code"), unknown)

    def test_tools_call_enforces_role_workspace_spoofing_column_force_and_ownership(self):
        denied = self._result(self._rpc({"jsonrpc": "2.0", "id": 1,
                                         "method": "tools/call",
                                         "params": {"name": "brain_review",
                                                    "arguments": {"claim_id": "c"}}},
                                        self.builder_token))
        self.assertTrue(denied["isError"])
        self.assertIn("ROLE GATE", denied["content"][0]["text"])

        task_id = "t-20261214-mcpmove"
        self._write_record("tasks", task_id, {
            "workspace": self.workspace, "agent": "opencode", "status": "backlog",
            "title": "Move gate", "created": "2026-12-14T10:00:00Z",
            "updated": "2026-12-14T10:00:00Z"})
        move = self._rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                          "params": {"name": "brain_move", "arguments": {
                              "task_id": task_id, "status": "planning"}}},
                         self.builder_token)[2]["result"]
        self.assertTrue(move["isError"])
        self.assertIn("cannot move", move["content"][0]["text"])
        force = self._rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                           "params": {"name": "brain_move", "arguments": {
                               "task_id": task_id, "status": "running", "force": True}}},
                          self.builder_token)[2]["result"]
        self.assertTrue(force["isError"])
        self.assertIn("force", force["content"][0]["text"])
        cross_workspace = self._rpc({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                     "params": {"name": "brain_tasks", "arguments": {
                                         "workspace": self.other_workspace}}},
                                    self.builder_token)[2]["result"]
        self.assertTrue(cross_workspace["isError"])
        self.assertIn("another workspace", cross_workspace["content"][0]["text"])
        spoof = self._rpc({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                           "params": {"name": "brain_post", "arguments": {
                               "text": "spoof", "agent": "agy"}}},
                          self.builder_token)[2]["result"]
        self.assertTrue(spoof["isError"])
        self.assertIn("bound to seat", spoof["content"][0]["text"])

        self._write_record("sessions", "s-20261214-notowned", {
            "workspace": self.workspace, "agent": "agy", "task_id": "t-20261214-other",
            "status": "active", "task": "other", "started": "2026-12-14T10:00:00Z",
            "lease_expires": "2099-12-31T23:59:59Z", "files": []})
        ownership = self._rpc({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                               "params": {"name": "brain_update", "arguments": {
                                   "session_id": "s-20261214-notowned",
                                   "progress": "spoof"}}},
                              self.builder_token)[2]["result"]
        self.assertTrue(ownership["isError"])
        self.assertIn("does not own", ownership["content"][0]["text"])

    def test_read_only_calls_work_while_vault_lock_is_held_and_mutations_timeout(self):
        lock = paths.lock(timeout=0.1, command="test held lock")
        lock.__enter__()
        try:
            started = time.monotonic()
            whoami = self._rpc({"jsonrpc": "2.0", "id": 1,
                                "method": "tools/call",
                                "params": {"name": "brain_whoami", "arguments": {}}},
                               self.builder_token)
            resource = self._rpc({"jsonrpc": "2.0", "id": 2,
                                  "method": "resources/read",
                                  "params": {"uri": "brain://session/whoami.json"}},
                                 self.builder_token)
            self.assertFalse(self._result(whoami)["isError"])
            self.assertEqual("brain://session/whoami.json",
                             self._result(resource)["contents"][0]["uri"])
            self.assertLess(time.monotonic() - started, 2.0)
            mutation = self._rpc({"jsonrpc": "2.0", "id": 3,
                                  "method": "tools/call",
                                  "params": {"name": "brain_claim", "arguments": {
                                      "text": "must time out"}}}, self.builder_token)[2]
            self.assertTrue(mutation["result"]["isError"])
            self.assertIn("lock", mutation["result"]["content"][0]["text"].lower())
        finally:
            lock.__exit__(None, None, None)

    def test_mutation_uses_session_seat_and_mcpfs_rejects_brain_wait(self):
        response = self._rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": "brain_post", "arguments": {
                                  "text": "posted as bound seat"}}}, self.builder_token)
        result = self._result(response)
        self.assertFalse(result["isError"], result)
        notes = coordination.read_notes(workspace=self.workspace, limit=10)
        self.assertEqual("opencode", notes[0]["agent"])
        blocked = self._rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                             "params": {"name": "brain_wait", "arguments": {}}},
                            self.operator_token, path="/mcp?client=mcpfs")[2]["result"]
        self.assertTrue(blocked["isError"])
        self.assertIn("ROLE GATE", blocked["content"][0]["text"])
        blocked_by_header = self._rpc(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "brain_wait", "arguments": {}}},
            self.operator_token,
            extra_headers={"X-MCP-Client": "mcpfs"})[2]["result"]
        self.assertTrue(blocked_by_header["isError"])
        self.assertIn("ROLE GATE", blocked_by_header["content"][0]["text"])

    def test_dispatch_wraps_mutation_with_bound_seat_override(self):
        observed = []

        def capture(self, method, path, query, body):
            observed.append(board.seat())
            return 200, {"success": True}

        with mock.patch.object(http.Handler, "_mcp_invoke_api", capture):
            response = self._rpc({"jsonrpc": "2.0", "id": 1,
                                  "method": "tools/call",
                                  "params": {"name": "brain_post", "arguments": {
                                      "text": "seat context"}}}, self.builder_token)
        self.assertFalse(response[2]["result"]["isError"])
        self.assertEqual(["opencode"], observed)

    def test_delete_revokes_session_token_but_preserves_operator_token(self):
        status, _, _ = self._request("/mcp", method="DELETE", token=self.builder_token)
        self.assertEqual(204, status)
        self.assertEqual(401, self._rpc({"jsonrpc": "2.0", "id": 1,
                                         "method": "ping"}, self.builder_token)[0])
        self.assertEqual(200, self._rpc({"jsonrpc": "2.0", "id": 2,
                                         "method": "ping"}, self.operator_token)[0])


if __name__ == "__main__":
    unittest.main()
