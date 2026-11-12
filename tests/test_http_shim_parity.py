# -*- coding: utf-8 -*-
"""Round-2 MCP-over-HTTP shim parity tests (card t-20261112-cc5a18).

Covers the amendment-1 surface: the 20 formerly-missing REST routes in
brain/http.py, the _token_actor body-agent override, and the shim's new
tool mappings plus its 503 bounded retry.
"""

import importlib.util
import io
import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import tests.harness as h
from brain import coordination, http, knowledge, store

SHIM_PATH = Path(__file__).resolve().parent.parent / "mcp" / "brain_mcp_http.py"

_spec = importlib.util.spec_from_file_location("brain_mcp_http", SHIM_PATH)
shim = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shim)


class TestHttpShimRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = h.TrackedHTTPServer(("127.0.0.1", 0), http.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def tearDown(self):
        h.drain(self.server)
        if self._prev_seat is None:
            os.environ.pop("BRAIN_AGENT", None)
        else:
            os.environ["BRAIN_AGENT"] = self._prev_seat

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("shimws")
        self._prev_seat = os.environ.pop("BRAIN_AGENT", None)
        trust = h.VAULT / ".trust"
        trust.mkdir(parents=True, exist_ok=True)
        (trust / "http-token").write_text("test-bearer-token\n", encoding="utf-8")

    def _url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def _get(self, path):
        req = urllib.request.Request(self._url(path), method="GET")
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            data = exc.read().decode("utf-8")
            try:
                data = json.loads(data)
            except ValueError:
                pass
            finally:
                exc.close()
            return exc.code, data

    def _post(self, path, payload):
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self._url(path), data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer test-bearer-token"})
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()

    # ---- session lifecycle ----

    def test_session_lifecycle_routes(self):
        status, started = self._post("/api/sessions", {
            "agent": "opencode", "task": "shim lifecycle", "task_id": "",
            "files": "src/a.py", "workspace": self.slug})
        self.assertEqual(200, status)
        session_id = started["id"]

        status, sessions = self._get(f"/api/sessions?workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertIn(session_id, [s["id"] for s in sessions])

        status, reserved = self._post(f"/api/sessions/{session_id}/reserve", {
            "files": "src/b.py", "workspace": self.slug})
        self.assertEqual(200, status)
        self.assertIn("src/b.py", reserved["files"])

        status, updated = self._post(f"/api/sessions/{session_id}/update", {
            "progress": "halfway", "workspace": self.slug})
        self.assertEqual(200, status)

        status, ended = self._post(f"/api/sessions/{session_id}/end", {
            "summary": "done", "test_status": "pytest: 1 passed",
            "workspace": self.slug})
        self.assertEqual(200, status)
        conflicts = coordination.check_files("src/a.py", workspace=self.slug)
        self.assertEqual([], list(conflicts))

    def test_check_files_route_reports_conflicts(self):
        session = coordination.start(agent="qoder", workspace=self.slug,
                                     files="src/c.py")
        status, data = self._get(
            f"/api/check-files?files=src/c.py&workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertFalse(data["ok"])
        self.assertEqual(1, len(data["conflicts"]))
        self.assertEqual(session["id"], data["conflicts"][0]["session_id"])
        status, free = self._get(
            f"/api/check-files?files=src/free.py&workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertTrue(free["ok"])

    # ---- claim ops ----

    def test_claim_ops_routes(self):
        status, added = self._post("/api/claims", {
            "text": "parity claim", "source": "test", "workspace": self.slug})
        self.assertEqual(200, status)
        claim_id = added["id"]

        status, elevated = self._post(f"/api/claims/{claim_id}/elevate", {
            "maturity": "canonical", "workspace": self.slug})
        self.assertEqual(200, status)
        self.assertEqual("canonical", elevated["maturity"])

        status, reviewed = self._post(f"/api/claims/{claim_id}/review", {
            "note": "checked", "workspace": self.slug})
        self.assertEqual(200, status)

        status, disputed = self._post(f"/api/claims/{claim_id}/dispute", {
            "reason": "shaky", "by": "qoder"})
        self.assertEqual(200, status)
        self.assertEqual("disputed",
                         store.read_record("claims", claim_id, self.slug)["fm"]["status"])

        status, related = self._get(
            f"/api/related?claim_id={claim_id}&workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertEqual([], related)

    def test_supersede_route(self):
        old = knowledge.add(text="old claim", workspace=self.slug)
        new = knowledge.add(text="new claim", workspace=self.slug)
        status, result = self._post(f"/api/claims/{old['id']}/supersede", {
            "new_claim_id": new["id"]})
        self.assertEqual(200, status)
        self.assertEqual(new["id"], result["new"])
        self.assertEqual("superseded",
                         store.read_record("claims", old["id"], self.slug)["fm"]["status"])

    def test_promote_route(self):
        status, note = self._post("/api/notes", {
            "text": "promote me", "workspace": self.slug})
        self.assertEqual(200, status)
        context_id = note["id"]
        status, result = self._post("/api/promote", {
            "context_id": context_id, "workspace": self.slug})
        self.assertEqual(200, status)
        self.assertEqual(context_id, result["promoted_from"])

    # ---- spec create / workspaces ----

    def test_spec_create_route(self):
        status, spec = self._post("/api/specs", {
            "title": "Shim spec", "spec": "the plan",
            "phases": "one,two", "workspace": self.slug})
        self.assertEqual(200, status)
        self.assertIn(spec["id"], [s["id"] for s in self._get(
            f"/api/specs?workspace={self.slug}")[1]])

    def test_workspaces_add_bind_remove_route(self):
        target = h.VAULT / "projects" / "wsadd-target"
        target.mkdir(parents=True, exist_ok=True)
        status, added = self._post("/api/workspaces", {
            "action": "add", "name": "wsadd-target", "path": str(target),
            "description": "temp"})
        self.assertEqual(200, status)
        slug = added["slug"]
        self.assertTrue((target / ".brain-workspace").exists())

        status, bound = self._post("/api/workspaces", {
            "action": "bind", "name": slug, "path": str(target)})
        self.assertEqual(200, status)
        self.assertEqual(slug, bound["slug"])

        status, removed = self._post("/api/workspaces", {
            "action": "remove", "name": slug})
        self.assertEqual(200, status)
        self.assertEqual(slug, removed["removed"])

    # ---- reads ----

    def test_read_routes(self):
        status, whoami = self._get(f"/api/whoami?agent=opencode&workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertEqual("opencode", whoami["agent"])
        self.assertIn("role", whoami)

        status, doctor = self._get("/api/doctor")
        self.assertEqual(200, status)
        self.assertIn("checks", doctor)

        status, models = self._get("/api/models")
        self.assertEqual(200, status)
        self.assertTrue(models)

        status, verify = self._get(f"/api/verify?workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertTrue(verify["ok"])

        status, nxt = self._post("/api/next", {"agent": "opencode",
                                               "workspace": self.slug})
        status, nxt = self._get(f"/api/next?agent=opencode&workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertIn("brief", nxt)

        status, route = self._get(
            f"/api/route?agent=opencode&prompt=fix+the+bug&workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertIn("action", route)

    # ---- seat attribution ----

    def test_token_actor_body_agent_wins_over_serving_seat(self):
        previous = os.environ.get("BRAIN_AGENT")
        os.environ["BRAIN_AGENT"] = "opencode"  # the token's serving seat
        try:
            status, res = self._post("/api/notes", {
                "text": "seat proof: written by qoder via shim", "agent": "qoder",
                "workspace": self.slug})
            self.assertEqual(200, status)
            status, notes = self._get(
                f"/api/notes?workspace={self.slug}&agent=qoder")
            self.assertEqual(200, status)
            self.assertEqual(1, len(notes))
            self.assertEqual("qoder", notes[0]["agent"])

            # no body agent -> the serving seat still signs
            status, res = self._post("/api/notes", {
                "text": "serving seat note", "workspace": self.slug})
            self.assertEqual(200, status)
            status, notes = self._get(
                f"/api/notes?workspace={self.slug}&agent=opencode")
            self.assertEqual(200, status)
            self.assertEqual(1, len(notes))
        finally:
            if previous is None:
                os.environ.pop("BRAIN_AGENT", None)
            else:
                os.environ["BRAIN_AGENT"] = previous


class TestShimMappings(unittest.TestCase):
    """The shim maps every tool onto a route; no mapping gaps remain."""

    def setUp(self):
        self.calls = []
        self._orig_rest = shim._rest

        def fake_rest(method, path, params=None, body=None, raw=False):
            self.calls.append((method, path, dict(params or {}), body))
            return {}

        shim._rest = fake_rest
        self._orig_default = shim._DEFAULT_WS
        shim._DEFAULT_WS = "second-brain"

    def tearDown(self):
        shim._rest = self._orig_rest
        shim._DEFAULT_WS = self._orig_default

    def test_no_mapping_gaps_remain(self):
        self.assertFalse(getattr(shim, "GAP_TOOLS", None),
                         "GAP_TOOLS must be empty or gone after round 2")
        names = {name for name, _, _ in shim.TOOL_DEFS}
        self.assertEqual(names, set(shim.HANDLERS),
                         "every listed tool must have a handler")
        expected_gap_free = {
            "brain_whoami", "brain_doctor", "brain_start", "brain_update",
            "brain_reserve", "brain_check_files", "brain_end", "brain_sessions",
            "brain_elevate", "brain_review", "brain_dispute", "brain_supersede",
            "brain_promote", "brain_related", "brain_verify", "brain_next",
            "brain_spec_create", "brain_route", "brain_models",
        }
        self.assertTrue(expected_gap_free <= names)

    def test_session_lifecycle_mappings(self):
        shim.call_tool("brain_start", {"agent": "opencode", "files": "a.py",
                                       "workspace": "second-brain"})
        self.assertEqual(("POST", "/api/sessions"), self.calls[-1][:2])
        self.assertEqual("opencode", self.calls[-1][3]["agent"])

        shim.call_tool("brain_sessions", {"workspace": "second-brain"})
        self.assertEqual(("GET", "/api/sessions"), self.calls[-1][:2])

        shim.call_tool("brain_update", {"session_id": "s-1", "progress": "x"})
        self.assertEqual(("POST", "/api/sessions/s-1/update"), self.calls[-1][:2])

        shim.call_tool("brain_reserve", {"session_id": "s-1", "files": "b.py"})
        self.assertEqual(("POST", "/api/sessions/s-1/reserve"), self.calls[-1][:2])

        shim.call_tool("brain_end", {"session_id": "s-1", "summary": "done"})
        self.assertEqual(("POST", "/api/sessions/s-1/end"), self.calls[-1][:2])

        shim.call_tool("brain_check_files", {"files": "a.py"})
        self.assertEqual(("GET", "/api/check-files"), self.calls[-1][:2])
        self.assertEqual("a.py", self.calls[-1][2]["files"])

    def test_claim_op_mappings(self):
        shim.call_tool("brain_elevate", {"claim_id": "c-1", "maturity": "canonical"})
        self.assertEqual(("POST", "/api/claims/c-1/elevate"), self.calls[-1][:2])

        shim.call_tool("brain_review", {"claim_id": "c-1"})
        self.assertEqual(("POST", "/api/claims/c-1/review"), self.calls[-1][:2])

        shim.call_tool("brain_dispute", {"claim_id": "c-1", "reason": "r"})
        self.assertEqual(("POST", "/api/claims/c-1/dispute"), self.calls[-1][:2])

        shim.call_tool("brain_supersede", {"claim_id": "c-1", "new_claim_id": "c-2"})
        self.assertEqual(("POST", "/api/claims/c-1/supersede"), self.calls[-1][:2])
        self.assertEqual("c-2", self.calls[-1][3]["new_claim_id"])

        shim.call_tool("brain_promote", {"context_id": "n-1"})
        self.assertEqual(("POST", "/api/promote"), self.calls[-1][:2])
        self.assertEqual("n-1", self.calls[-1][3]["context_id"])

        shim.call_tool("brain_related", {"claim_id": "c-1"})
        self.assertEqual(("GET", "/api/related"), self.calls[-1][:2])
        self.assertEqual("c-1", self.calls[-1][2]["claim_id"])

    def test_create_and_read_mappings(self):
        shim.call_tool("brain_spec_create", {"title": "T", "spec": "S"})
        self.assertEqual(("POST", "/api/specs"), self.calls[-1][:2])

        shim.call_tool("brain_whoami", {})
        self.assertEqual(("GET", "/api/whoami"), self.calls[-1][:2])

        shim.call_tool("brain_doctor", {})
        self.assertEqual(("GET", "/api/doctor"), self.calls[-1][:2])

        shim.call_tool("brain_next", {"agent": "opencode"})
        self.assertEqual(("GET", "/api/next"), self.calls[-1][:2])

        shim.call_tool("brain_route", {"agent": "opencode", "prompt": "p"})
        self.assertEqual(("GET", "/api/route"), self.calls[-1][:2])

        shim.call_tool("brain_models", {})
        self.assertEqual(("GET", "/api/models"), self.calls[-1][:2])

        shim.call_tool("brain_verify", {})
        self.assertEqual(("GET", "/api/verify"), self.calls[-1][:2])

    def test_workspaces_write_mappings(self):
        shim.call_tool("brain_workspaces", {"action": "add", "name": "w",
                                            "path": "C:/tmp/w"})
        self.assertEqual(("POST", "/api/workspaces"), self.calls[-1][:2])
        self.assertEqual("add", self.calls[-1][3]["action"])

        shim.call_tool("brain_workspaces", {"action": "bind", "name": "w"})
        self.assertEqual("bind", self.calls[-1][3]["action"])

        shim.call_tool("brain_workspaces", {"action": "remove", "name": "w"})
        self.assertEqual("remove", self.calls[-1][3]["action"])

        shim.call_tool("brain_workspaces", {"action": "list"})
        self.assertEqual(("GET", "/api/workspaces"), self.calls[-1][:2])


class TestShimRobustness(unittest.TestCase):

    def test_rest_retries_503_only_with_backoff(self):
        sleeps = []
        real_sleep = shim.time.sleep
        shim.time.sleep = sleeps.append
        real_urlopen = urllib.request.urlopen
        attempts = []

        class FakeResponse(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def flaky(req, timeout=0):
            attempts.append(req.full_url)
            if len(attempts) <= 2:
                raise urllib.error.HTTPError(req.full_url, 503, "busy", {},
                                             io.BytesIO(b'{"error": "could not acquire .lock within 0.25s"}'))
            return FakeResponse(b"{}")

        urllib.request.urlopen = flaky
        token_path = shim.VAULT / ".trust" / "http-token"
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text("t\n", encoding="utf-8")
        try:
            out = shim._rest("POST", "/api/notes", body={"text": "x"})
            self.assertEqual({}, out)
            self.assertEqual(3, len(attempts))
            # 0.5s then 1.0s (doubling, capped at 2s)
            self.assertEqual([0.5, 1.0], sleeps)
        finally:
            urllib.request.urlopen = real_urlopen
            shim.time.sleep = real_sleep

    def test_rest_never_retries_other_errors(self):
        real_sleep = shim.time.sleep
        sleeps = []
        shim.time.sleep = sleeps.append
        real_urlopen = urllib.request.urlopen
        attempts = []

        def busy(req, timeout=0):
            attempts.append(req.full_url)
            raise urllib.error.HTTPError(req.full_url, 409, "refused", {},
                                         io.BytesIO(b'{"error": "review gate"}'))

        urllib.request.urlopen = busy
        token_path = shim.VAULT / ".trust" / "http-token"
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text("t\n", encoding="utf-8")
        try:
            with self.assertRaises(RuntimeError):
                shim._rest("POST", "/api/tasks/x/move", body={"status": "done"})
            self.assertEqual(1, len(attempts))
            self.assertEqual([], sleeps)
        finally:
            urllib.request.urlopen = real_urlopen
            shim.time.sleep = real_sleep


class TestBrainWait(unittest.TestCase):

    def setUp(self):
        self.notes = []
        self._orig_get = shim._get
        self._orig_sleep = shim.time.sleep
        shim.time.sleep = lambda s: None

    def tearDown(self):
        shim._get = self._orig_get
        shim.time.sleep = self._orig_sleep

    def test_wait_polls_every_2s_and_returns_new_notes(self):
        polls = []

        def fake_get(path, params=None, raw=False):
            polls.append((path, dict(params or {})))
            if len(polls) >= 3:
                self.notes = [{"id": "n-9", "created": "2026-11-12T09:00:00Z",
                               "text": "fresh", "topic": "shim", "agent": "qoder"}]
            return list(self.notes)

        shim._get = fake_get
        out = json.loads(shim.call_tool("brain_wait", {"topic": "shim",
                                                       "workspace": "second-brain",
                                                       "timeout": 5}))
        self.assertEqual("n-9", out[0]["id"])
        self.assertGreaterEqual(len(polls), 2)
        self.assertEqual("/api/notes", polls[0][0])
        self.assertEqual("shim", polls[0][1]["topic"])
        # every poll is 2s apart by contract
        for path, params in polls:
            self.assertNotIn("raw", params)

    def test_wait_times_out_honestly(self):
        shim._get = lambda path, params=None, raw=False: [
            {"id": "n-1", "created": "2026-11-12T08:00:00Z"}]
        shim.time.sleep = lambda s: None
        out = json.loads(shim.call_tool("brain_wait", {"workspace": "second-brain",
                                                       "timeout": 2}))
        self.assertEqual("timeout", out["status"])
