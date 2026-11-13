# -*- coding: utf-8 -*-
"""API contract and integration tests for Server-Sent Events (/api/events/stream).

Mission Control Phase 2 (P1: Authoritative Event Streaming).
"""

import json
import threading
import time
import unittest
import urllib.error
import urllib.request

import tests.harness as h
from brain import events, http


class TestSSEEventStream(unittest.TestCase):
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
        self.slug = h.fresh_workspace("ssews")

    def _url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def test_sse_handshake_and_headers(self):
        """Verify standard SSE HTTP response headers and connected handshake frame."""
        req = urllib.request.Request(self._url(f"/api/events/stream?workspace={self.slug}&once=1"))
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
            self.assertIn("no-cache", resp.headers.get("Cache-Control", ""))
            body = resp.read().decode("utf-8")

        self.assertIn("event: connected", body)
        self.assertIn('"connected": true', body)
        self.assertIn(f'"workspace": "{self.slug}"', body)

    def test_sse_replay_historical_events(self):
        """Verify replaying events using ?since=<seq> parameter."""
        # Emit 3 sequential events
        e1 = events.emit("TEST_EVENT_1", workspace=self.slug, payload={"msg": "first"})
        e2 = events.emit("TEST_EVENT_2", workspace=self.slug, payload={"msg": "second"})
        e3 = events.emit("TEST_EVENT_3", workspace=self.slug, payload={"msg": "third"})

        # Ask for events since sequence 1
        req = urllib.request.Request(self._url(f"/api/events/stream?workspace={self.slug}&since={e1['sequence']}&once=1"))
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode("utf-8")

        self.assertIn("event: TEST_EVENT_2", body)
        self.assertIn("event: TEST_EVENT_3", body)
        self.assertNotIn("event: TEST_EVENT_1", body)
        self.assertIn(f"id: {e2['sequence']}", body)
        self.assertIn(f"id: {e3['sequence']}", body)

    def test_sse_last_event_id_header_replay(self):
        """Verify replaying events using standard Last-Event-ID HTTP request header."""
        e1 = events.emit("HIST_1", workspace=self.slug, payload={"n": 1})
        e2 = events.emit("HIST_2", workspace=self.slug, payload={"n": 2})
        e3 = events.emit("HIST_3", workspace=self.slug, payload={"n": 3})

        headers = {"Last-Event-ID": str(e2["sequence"])}
        req = urllib.request.Request(self._url(f"/api/events/stream?workspace={self.slug}&once=1"), headers=headers)
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode("utf-8")

        self.assertNotIn("event: HIST_1", body)
        self.assertNotIn("event: HIST_2", body)
        self.assertIn("event: HIST_3", body)
        self.assertIn(f"id: {e3['sequence']}", body)

    def test_sse_live_streaming_delivery(self):
        """Verify live event emitted after connection is delivered over the open stream."""
        e_init = events.emit("INIT_EV", workspace=self.slug)
        collected = []

        def reader():
            req = urllib.request.Request(
                self._url(f"/api/events/stream?workspace={self.slug}&since={e_init['sequence']}&limit=1")
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = resp.read().decode("utf-8")
                collected.append(data)

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        time.sleep(0.3)  # Let reader establish connection

        # Emit live event
        events.emit("LIVE_BURST", workspace=self.slug, payload={"burst": "success"})
        t.join(timeout=3)

        self.assertEqual(len(collected), 1)
        self.assertIn("event: LIVE_BURST", collected[0])
        self.assertIn('"burst": "success"', collected[0])

    def test_sse_heartbeat_ping(self):
        """Verify keep-alive comment (: ping\n\n) is transmitted when stream is idle."""
        req = urllib.request.Request(self._url(f"/api/events/stream?workspace={self.slug}&heartbeat=0.15&once=0"))
        with urllib.request.urlopen(req, timeout=5) as resp:
            # Read first chunk including handshake and heartbeat
            chunk = resp.read(512).decode("utf-8")
            self.assertIn(": ping", chunk)

    def test_sse_requires_scope(self):
        """Verify endpoint fails closed when workspace scope is missing."""
        req = urllib.request.Request(self._url("/api/events/stream"))
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

    def test_logs_stream_handshake_and_waiting(self):
        """Verify /api/logs/stream returns SSE headers and waiting status when no log file exists."""
        req = urllib.request.Request(self._url(f"/api/logs/stream?workspace={self.slug}&task_id=t-unknown&once=1"))
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
            body = resp.read().decode("utf-8")

        self.assertIn("event: status", body)
        self.assertIn('"status": "waiting"', body)
        self.assertIn('"task_id": "t-unknown"', body)

    def test_logs_stream_existing_file_and_tail(self):
        """Verify /api/logs/stream streams existing lines from a task log file."""
        from brain.paths import logs_dir
        ldir = logs_dir(self.slug)
        ldir.mkdir(parents=True, exist_ok=True)
        log_file = ldir / "t-test123.log"
        log_file.write_text("line 1: start\nline 2: running\nline 3: pass\n", encoding="utf-8")

        req = urllib.request.Request(self._url(f"/api/logs/stream?workspace={self.slug}&task_id=t-test123&once=1"))
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode("utf-8")

        self.assertIn("event: status", body)
        self.assertIn('"status": "streaming"', body)
        self.assertIn("event: log", body)
        self.assertIn("line 1: start", body)
        self.assertIn("line 2: running", body)
        self.assertIn("line 3: pass", body)
