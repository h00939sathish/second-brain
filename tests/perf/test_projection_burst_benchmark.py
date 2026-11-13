# -*- coding: utf-8 -*-
"""Performance benchmark: State projection, 100+ tasks scaling, burst events, and log streaming.

Part of Task t-20261113-c740ce (spec-20261113-747285 / P1).
"""

import json
import os
import sys
import threading
import time
import unittest
import urllib.request
import urllib.error

import tests.harness as h
from brain import board, events, http, store, workspaces as ws_mod


class TestProjectionAndBurstBenchmark(unittest.TestCase):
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
        self.slug = h.fresh_workspace("benchws")
        trust = h.VAULT / ".trust"
        trust.mkdir(parents=True, exist_ok=True)
        (trust / "http-token").write_text("test-token\n", encoding="utf-8")

    def _url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def _get(self, path):
        t0 = time.perf_counter()
        req = urllib.request.Request(self._url(path), method="GET")
        with urllib.request.urlopen(req) as resp:
            data = resp.read()
            dur = time.perf_counter() - t0
            content_type = resp.headers.get("Content-Type", "")
            parsed = json.loads(data.decode("utf-8")) if "application/json" in content_type else data.decode("utf-8")
            return resp.status, parsed, dur, len(data)

    def test_01_endpoint_barrage_vs_consolidated_state(self):
        """Benchmark the current 8-endpoint barrage against a consolidated state endpoint."""
        # Create small baseline workload: 10 tasks
        for i in range(10):
            board.create_task(
                title=f"Task {i}",
                workspace=self.slug,
                agent="agy" if i % 2 == 0 else "opencode",
                phase=f"P{i % 4 + 1}",
            )

        scope = f"?workspace={self.slug}"
        endpoints = [
            f"/api/status",
            f"/api/tasks{scope}",
            f"/api/leases{scope}",
            f"/api/handoffs{scope}",
            f"/api/context{scope}",
            f"/api/logs{scope}",
            f"/api/graph{scope}",
            f"/api/agents{scope}",
        ]

        # 1. Measure sequential barrage (what a naive browser loop or unbatched fetch does)
        t_start = time.perf_counter()
        total_barrage_bytes = 0
        latencies = []
        for ep in endpoints:
            st, data, dur, b_len = self._get(ep)
            self.assertEqual(200, st)
            latencies.append(dur)
            total_barrage_bytes += b_len
        total_barrage_dur = time.perf_counter() - t_start

        # 2. Measure consolidated state endpoint
        st_c, data_c, dur_c, bytes_c = self._get(f"/api/mission-control/state{scope}")
        self.assertEqual(200, st_c)
        self.assertIn("tasks", data_c)
        self.assertEqual(10, len(data_c["tasks"]))

        # Assertions and metrics validation
        self.assertGreater(total_barrage_dur, 0)
        self.assertGreater(dur_c, 0)

        # Record benchmark payload in test output metadata
        print(f"\n[BENCHMARK] 8-Endpoint Barrage: {total_barrage_dur * 1000:.1f}ms total, {total_barrage_bytes} bytes across 8 requests")
        print(f"[BENCHMARK] Consolidated State: {dur_c * 1000:.1f}ms, {bytes_c} bytes in 1 request")
        print(f"[BENCHMARK] Latency reduction potential: {(1.0 - (dur_c / total_barrage_dur)) * 100:.1f}%")

    def test_02_100_plus_tasks_scaling_latency(self):
        """Benchmark backend state projection scaling with 100+ tasks in a single workspace."""
        task_count = 100
        agents = ["agy", "opencode", "codex", "claude"]
        statuses = ["ready", "running", "review", "done", "blocked"]

        t_create_start = time.perf_counter()
        for i in range(task_count):
            ag = agents[i % len(agents)]
            st = statuses[i % len(statuses)]
            board.create_task(
                title=f"Scaling Benchmark Task {i:03d} [{st}]",
                workspace=self.slug,
                agent=ag,
                phase=f"P{(i % 6) + 1}",
            )
        create_duration = time.perf_counter() - t_create_start

        # Cold projection
        st_cold, data_cold, dur_cold, bytes_cold = self._get(f"/api/mission-control/state?workspace={self.slug}")
        self.assertEqual(200, st_cold)
        self.assertEqual(100, len(data_cold["tasks"]))

        # Warm projection (cached receipts & indexing)
        st_warm, data_warm, dur_warm, bytes_warm = self._get(f"/api/mission-control/state?workspace={self.slug}")
        self.assertEqual(200, st_warm)

        # Baseline constraints: cold < 3.5s on Windows NTFS, warm < 500ms
        self.assertLess(dur_cold, 3.5, "Cold state projection should remain under 3.5s on local disk")
        self.assertLess(dur_warm, 0.5, "Warm state projection should remain under 500ms using batch cache")

        print(f"\n[BENCHMARK 100+ Tasks] Created 100 tasks in {create_duration:.2f}s ({create_duration/100*1000:.1f}ms/task)")
        print(f"[BENCHMARK 100+ Tasks] Cold Projection: {dur_cold * 1000:.1f}ms, {bytes_cold / 1024:.1f} KB")
        print(f"[BENCHMARK 100+ Tasks] Warm Projection: {dur_warm * 1000:.1f}ms, {bytes_warm / 1024:.1f} KB")

    def test_03_event_burst_ingestion_and_stream_replay(self):
        """Benchmark 50 rapid sequential domain events, disk serialization, and SSE replay."""
        burst_count = 50
        event_types = ["HEARTBEAT", "TASK_MUTATION", "LEASE_ACQUIRED", "LEASE_RELEASED", "MESSAGE_SENT"]

        t_burst_start = time.perf_counter()
        for i in range(burst_count):
            events.emit(
                event_types[i % len(event_types)],
                stage="RUN",
                actor="agent:benchmarker",
                workspace=self.slug,
                payload={"index": i, "timestamp_ms": int(time.time() * 1000)},
            )
        burst_duration = time.perf_counter() - t_burst_start
        rate = burst_count / burst_duration

        # Test SSE once stream drain for sequence replay
        st_sse, sse_body, dur_sse, bytes_sse = self._get(f"/api/events/stream?workspace={self.slug}&since=0&once=1")
        self.assertEqual(200, st_sse)
        self.assertIn("id:", sse_body)
        self.assertIn("event:", sse_body)

        print(f"\n[BENCHMARK Event Burst] Emitted {burst_count} events in {burst_duration * 1000:.1f}ms ({rate:.1f} events/sec)")
        print(f"[BENCHMARK Event Stream Replay] Replayed in {dur_sse * 1000:.1f}ms ({bytes_sse} bytes transferred)")

        self.assertGreater(rate, 20.0, "Event persistence rate should exceed 20 events/s")
        self.assertLess(dur_sse, 0.5, "SSE once replay should take under 500ms")

    def test_04_live_log_stream_burst(self):
        """Benchmark streaming 200 log lines via /api/logs/stream."""
        task_id = "t-bench-log-01"
        log_dir = ws_mod.subdir(self.slug, "logs")
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / f"{task_id}.run.log"

        lines = [f"[2026-11-13T08:00:{i%60:02d}Z] INFO Step {i:03d} execution trace log line with realistic metadata\n" for i in range(200)]
        log_file.write_text("".join(lines), encoding="utf-8")

        # Drain 200 lines
        st_log, log_body, dur_log, bytes_log = self._get(f"/api/logs/stream?workspace={self.slug}&task_id={task_id}&tail=200&once=1")
        self.assertEqual(200, st_log)
        self.assertIn("event: log", log_body)
        self.assertIn("Step 199", log_body)

        print(f"\n[BENCHMARK Log Stream Burst] Streamed 200 log lines ({bytes_log} bytes) in {dur_log * 1000:.1f}ms")
        self.assertLess(dur_log, 0.5, "200-line log burst drain should take under 500ms")


if __name__ == "__main__":
    unittest.main()
