# -*- coding: utf-8 -*-
"""Tests for Mission Control HTTP API."""

import json
import os
import threading
import unittest
from unittest import mock
import urllib.request

import tests.harness as h
from brain import board, coordination, debate_loop, http, messaging, store


class TestHttpApi(unittest.TestCase):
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

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("httpws")
        trust = h.VAULT / ".trust"
        trust.mkdir(parents=True, exist_ok=True)
        (trust / "http-token").write_text("test-bearer-token\n", encoding="utf-8")

    def _url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def _get(self, path):
        req = urllib.request.Request(self._url(path), method="GET")
        try:
            with urllib.request.urlopen(req) as resp:
                data = resp.read().decode("utf-8")
                return resp.status, json.loads(data) if "application/json" in resp.headers.get("Content-Type", "") else data
        except urllib.error.HTTPError as exc:
            data = exc.read().decode("utf-8")
            return exc.code, json.loads(data) if "application/json" in exc.headers.get("Content-Type", "") else data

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

    def test_squad_endpoints(self):
        status, data = self._get(f"/api/squad?workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertEqual(self.slug, data["workspace"])
        self.assertIn("roles", data)

        # Set role
        status, post_res = self._post("/api/squad/role", {
            "role": "builder",
            "agent": "claude",
            "workspace": self.slug,
        })
        self.assertEqual(200, status)
        self.assertTrue(post_res["success"])
        self.assertEqual("claude", post_res["roles"]["builder"])

        # Re-fetch squad
        status, data = self._get(f"/api/squad?workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertEqual("claude", data["roles"]["builder"])

    def test_notes_chatroom_endpoints(self):
        # Post note with topic
        status, res = self._post("/api/notes", {
            "text": "Meeting notes for architecture sync",
            "agent": "agy",
            "topic": "architecture",
            "workspace": self.slug,
        })
        self.assertEqual(200, status)
        self.assertTrue(res["success"])

        # Read notes filtered by topic
        status, notes = self._get(f"/api/notes?workspace={self.slug}&topic=architecture")
        self.assertEqual(200, status)
        self.assertEqual(1, len(notes))
        self.assertEqual("architecture", notes[0]["topic"])
        self.assertEqual("Meeting notes for architecture sync", notes[0]["text"])

    def test_deliberation_flow_endpoints(self):
        # Create a task first
        t = board.create_task("Deliberation test task", workspace=self.slug, agent="claude")
        task_id = t["id"]

        # Open deliberation room (stub seat probes: tests never launch real CLIs)
        seats = [debate_loop.Seat(agent="claude", declared_role="builder", healthy=True)]
        with mock.patch.object(debate_loop, "probe_all", return_value=seats), \
             mock.patch.object(debate_loop, "busy_agents", return_value=set()):
            status, res = self._post("/api/deliberation/open", {
                "task_id": task_id,
                "workspace": self.slug,
                "risk": "normal",
            })
        self.assertEqual(200, status)
        self.assertTrue(res["success"])

        # Get room
        status, room = self._get(f"/api/deliberation?task={task_id}&workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertEqual(task_id, room["context"]["task_id"])
        self.assertEqual("OPEN", room["context"]["status"])

        # Post message to room
        status, post_msg = self._post("/api/deliberation/post", {
            "task_id": task_id,
            "sender": "agy",
            "type": "QUESTION",
            "body": "Ready to coordinate on this task.",
            "workspace": self.slug,
        })
        self.assertEqual(200, status)
        self.assertTrue(post_msg["success"])

        # Adjudicate (blocked because no proposals submitted yet)
        status, adj = self._post("/api/deliberation/adjudicate", {
            "task_id": task_id,
            "workspace": self.slug,
        })
        self.assertEqual(409, status)
        self.assertFalse(adj["ok"])
        self.assertEqual("BLOCKED", adj["status"])

    def test_agents_empty_workspace(self):
        status, data = self._get(f"/api/agents?workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertEqual([], data)

    def test_agents_derives_running_presence_and_detail(self):
        task = board.create_task("Build presence", workspace=self.slug, agent="qoder")
        session = coordination.start(agent="qoder", workspace=self.slug,
                                     task_id=task["id"], files="src/App.tsx")
        previous_seat = os.environ.get("BRAIN_AGENT")
        os.environ["BRAIN_AGENT"] = "opencode"
        try:
            messaging.send("Presence is ready for review", sender="opencode",
                           recipient="qoder", workspace=self.slug, task_id=task["id"])
        finally:
            if previous_seat is None:
                os.environ.pop("BRAIN_AGENT", None)
            else:
                os.environ["BRAIN_AGENT"] = previous_seat

        status, data = self._get(f"/api/agents?workspace={self.slug}")
        self.assertEqual(200, status)
        agent = next(item for item in data if item["id"] == "qoder")
        self.assertEqual(self.slug, agent["workspace"])
        self.assertEqual("running", agent["status"])
        self.assertEqual(task["id"], agent["currentTask"]["id"])
        self.assertEqual("Build presence", agent["currentTask"]["title"])
        self.assertEqual(["src/App.tsx"], agent["leases"])
        self.assertEqual(1, agent["unreadCount"])
        self.assertEqual("Presence is ready for review", agent["messages"][0]["body"])
        self.assertEqual(session["id"], agent["sessions"][0]["id"])
        self.assertEqual(task["id"], agent["tasks"][0]["id"])
        self.assertTrue(agent["lastEventAt"])

    def test_agents_derives_blocked_review_idle_and_stale(self):
        board.create_task("Waiting on operator", workspace=self.slug,
                          agent="claude", status="blocked")
        board.create_task("Review the diff", workspace=self.slug,
                          agent="agy", status="review")
        board.create_task("Queued work", workspace=self.slug, agent="opencode")
        store.write_record("sessions", {
            "id": "s-20200101-000000",
            "agent": "codex",
            "project": self.slug,
            "workspace": self.slug,
            "task": "Old work",
            "task_id": "",
            "branch": "",
            "worktree": "",
            "status": "ended",
            "files": [],
            "lease_expires": "",
            "started": "2020-01-01T00:00:00Z",
            "updated": "2020-01-01T00:00:00Z",
            "ended": "2020-01-01T01:00:00Z",
        }, "", workspace=self.slug)

        status, data = self._get(f"/api/agents?workspace={self.slug}")
        self.assertEqual(200, status)
        states = {item["id"]: item["status"] for item in data}
        self.assertEqual("blocked", states["claude"])
        self.assertEqual("review", states["agy"])
        self.assertEqual("idle", states["opencode"])
        self.assertEqual("stale", states["codex"])

    def test_agents_respects_workspace_scope(self):
        board.create_task("Visible", workspace=self.slug, agent="qoder")
        other = h.fresh_workspace("other")
        board.create_task("Other workspace", workspace=other, agent="claude")

        scoped_status, scoped = self._get(f"/api/agents?workspace={self.slug}")
        self.assertEqual(200, scoped_status)
        self.assertNotIn("claude", {item["id"] for item in scoped})
        every_status, every = self._get("/api/agents?all=1")
        self.assertEqual(200, every_status)
        self.assertIn((other, "claude"), {(item["workspace"], item["id"]) for item in every})
