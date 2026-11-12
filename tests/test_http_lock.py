# -*- coding: utf-8 -*-
"""Lock participation tests for HTTP mutations."""

import json
import multiprocessing
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import tests.harness as h
from brain import board, http
from brain.paths import FileLock, lock


def _hold_lock(path, ready, release):
    """Run in a separate process so Windows enforces the advisory lock."""
    with FileLock(Path(path), timeout=1):
        ready.set()
        release.wait(60)  # longer than the 30s readiness bound so a slow spawn can't leak


class TestHttpMutationLocking(unittest.TestCase):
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
        self.slug = h.fresh_workspace("http-lock")
        trust = h.VAULT / ".trust"
        trust.mkdir(parents=True, exist_ok=True)
        (trust / "http-token").write_text("test-bearer-token\n", encoding="utf-8")

    def _request(self, path, method="GET", payload=None):
        headers = {}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers.update({"Content-Type": "application/json",
                            "Authorization": "Bearer test-bearer-token"})
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                                     method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=2) as response:
                return response.status, dict(response.headers), json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, dict(exc.headers), json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()

    def _holder(self, readiness=30):
        ready, release = multiprocessing.Event(), multiprocessing.Event()
        proc = multiprocessing.Process(target=_hold_lock,
                                       args=(str(h.VAULT / ".lock"), ready, release))
        self.holder_proc = proc

        def release_holder():
            release.set()
            proc.join(3)
            if proc.is_alive():
                proc.terminate()
                proc.join()

        proc.start()
        self.addCleanup(release_holder)  # registered before the readiness wait: no leak path
        if ready.wait(readiness):
            return proc
        # Timeout: kill the child now or it keeps .lock and cascades failures elsewhere.
        release_holder()
        self.fail(f"lock holder did not become ready in {readiness}s; "
                  f"child killed (pid {proc.pid})")

    def _payload(self, title="locked mutation"):
        return {"title": title, "workspace": self.slug, "agent": "claude"}

    def test_holder_readiness_timeout_kills_child_and_frees_lock(self):
        """Red-first (t-20261106-0498ab): a readiness timeout must not leak the child."""
        with self.assertRaises(AssertionError) as caught:
            self._holder(readiness=0.001)
        proc = self.holder_proc
        self.assertFalse(proc.is_alive(),
                         "leaked lock-holder child survived readiness timeout")
        # The lock must be acquirable immediately: no leaked holder keeps it.
        with FileLock(Path(h.VAULT / ".lock"), timeout=1):
            pass
        self.assertIn("child killed", str(caught.exception))

    def test_held_lock_makes_post_return_retryable_503(self):
        self._holder()
        status, headers, data = self._request("/api/tasks", method="POST", payload=self._payload())
        self.assertEqual(503, status)
        self.assertEqual("1", headers.get("Retry-After"))
        self.assertIn("holder", data)

    def test_read_only_agents_stays_fast_while_mutation_lock_is_held(self):
        self._holder()
        started = time.monotonic()
        status, _, _ = self._request(f"/api/agents?workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertLess(time.monotonic() - started, 0.2)

    def test_lock_owner_metadata_is_removed_on_release(self):
        owner_path = h.VAULT / ".lock.owner"
        with lock(timeout=0.1, command="http POST /api/tasks", workspace=self.slug):
            owner = json.loads(owner_path.read_text(encoding="utf-8"))
            self.assertEqual(self.slug, owner["workspace"])
            self.assertEqual("http POST /api/tasks", owner["command"])
            self.assertIn("pid", owner)
            self.assertIn("started_at", owner)
            self.assertIn("host", owner)
        self.assertFalse(owner_path.exists())

    def test_http_mutation_emitting_event_does_not_deadlock(self):
        status, _, data = self._request("/api/tasks", method="POST", payload=self._payload())
        self.assertEqual(200, status)
        self.assertTrue(board.get_task(data["id"], self.slug))

    def test_cli_lock_status_reports_owner_without_taking_lock(self):
        with lock(timeout=0.1, command="test holder", workspace=self.slug):
            code, stdout, _ = h.run("lock", "status", "-w", self.slug, expect=None)
        self.assertEqual(0, code)
        self.assertIn("test holder", stdout)


if __name__ == "__main__":
    unittest.main()
