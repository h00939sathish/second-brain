# -*- coding: utf-8 -*-
"""API contract tests for Mission Control projection endpoints and provider/executor adapters.

spec-20261112-1f8063 (Phase 3 / Task 3).
"""

import tests.harness as h
import json
import threading
import unittest
import urllib.request
import urllib.error

from brain import board, coordination, events, http, models, store


class TestMissionControlProjection(unittest.TestCase):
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
        self.slug = h.fresh_workspace("projws")
        trust = h.VAULT / ".trust"
        trust.mkdir(parents=True, exist_ok=True)
        (trust / "http-token").write_text("test-token\n", encoding="utf-8")

        # Create upstream spec and tasks with DAG relationships
        spec = board.create_spec(
            title="Spec MC",
            spec="Overview...",
            phases="P1,P2,P3",
            workspace=self.slug,
        )
        self.t1 = board.create_task(
            title="Card 1",
            workspace=self.slug,
            agent="agy",
            phase="P1",
            spec_id=spec["id"],
        )
        self.t2 = board.create_task(
            title="Card 2",
            workspace=self.slug,
            agent="opencode",
            phase="P2",
            spec_id=spec["id"],
            depends_on=self.t1["id"],
        )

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

    def test_mission_control_state_projection(self):
        status, data = self._get(f"/api/mission-control/state?workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertEqual("canonical_engine", data["provenance"])
        self.assertTrue(data["freshness"])
        self.assertEqual(self.slug, data["workspace"])

        # Hydration & Reconnect checks (P1.1)
        self.assertIn("health", data)
        self.assertTrue(data["health"]["ok"])
        self.assertIn("trust_capability", data)
        self.assertIn("trust_mode", data)
        self.assertIn("sessions", data)
        self.assertIsInstance(data["sessions"], list)

        # Tasks projection checks
        tasks = {t["id"]: t for t in data["tasks"]}
        self.assertIn(self.t1["id"], tasks)
        self.assertIn(self.t2["id"], tasks)

        # DAG node states: t1 has no deps -> satisfied if done else in_progress/ready
        # t2 depends on t1 (which is in backlog) -> unmet_prerequisites
        self.assertEqual("unmet_prerequisites", tasks[self.t2["id"]]["dag_state"])
        self.assertEqual([self.t1["id"]], tasks[self.t2["id"]]["depends_on"])
        self.assertEqual("P2", tasks[self.t2["id"]]["phase"])

        # Executors capability checks
        executors = data["executors"]
        self.assertIn("local_process", executors)
        self.assertIn("http_surface", executors)
        self.assertTrue(executors["local_process"]["supports_streaming_logs"])
        self.assertFalse(executors["local_process"]["supports_pty_terminal"])

        # Capabilities / Scope cuts: speculative controls are explicitly false
        caps = data["capabilities"]
        self.assertTrue(caps["supports_diff_inspection"])
        self.assertTrue(caps["supports_attestation"])
        self.assertFalse(caps["supports_autonomous_board_pickup"])
        self.assertFalse(caps["supports_drag_to_form_teams"])
        self.assertFalse(caps["supports_speculative_health_bars"])
        self.assertFalse(caps["supports_bearer_only_remote_control"])
        self.assertFalse(caps["supports_unbacked_retry"])

    def test_mission_control_capabilities_endpoint(self):
        status, data = self._get(f"/api/mission-control/capabilities?workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertEqual("canonical_engine", data["provenance"])
        self.assertIn("executors", data)
        self.assertIn("capabilities", data)
        self.assertFalse(data["capabilities"]["supports_autonomous_board_pickup"])

    def test_mission_control_agents_endpoint(self):
        status, data = self._get(f"/api/mission-control/agents?workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertEqual("canonical_engine", data["provenance"])
        self.assertIn("agents", data)
        self.assertIsInstance(data["agents"], list)

    def test_executor_adapter_boundary_and_local_cli(self):
        # Real local executor representation
        adapter = models.get_executor_adapter("local_process", workspace=self.slug, agent="opencode")
        desc = adapter.describe()
        self.assertEqual("local_process", desc["name"])
        self.assertEqual("opencode", desc["agent"])
        self.assertIn("timeout", desc["failure_modes"])
        self.assertIn("run", desc["commands"])
        self.assertIn("status", desc["commands"])
        self.assertIn("supports_streaming_logs", desc["capabilities"])

        # Unknown / unavailable executor profile
        unknown = models.get_executor_adapter("unsupported_cloud_provider", workspace=self.slug)
        u_desc = unknown.describe()
        self.assertFalse(u_desc["available"])
        self.assertIn("Unknown executor/adapter profile", u_desc["unavailable_reason"])

    def test_mission_control_state_receipt_batch_indexing_and_cache(self):
        from brain import evidence
        import time

        # Record a receipt for t1
        rcpt = evidence.record_receipt(
            task_id=self.t1["id"],
            command="python -m pytest",
            exit_code=0,
            stdout="1 passed",
            workspace=self.slug,
        )
        self.assertTrue(rcpt["receipt_id"])

        # Fetch state - first pass hydrates and caches
        t0 = time.time()
        status, data = self._get(f"/api/mission-control/state?workspace={self.slug}")
        dur1 = time.time() - t0
        self.assertEqual(200, status)

        tasks = {t["id"]: t for t in data["tasks"]}
        self.assertIn(tasks[self.t1["id"]]["evidence_status"], ("bootstrap_verified", "witness_verified"))

        # Subsequent pass should be instant (<0.5s) using cache
        t1 = time.time()
        status, data2 = self._get(f"/api/mission-control/state?workspace={self.slug}")
        dur2 = time.time() - t1
        self.assertEqual(200, status)
        self.assertLess(dur2, 0.5)


if __name__ == "__main__":
    unittest.main()
