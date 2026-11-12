# -*- coding: utf-8 -*-
"""Security boundary tests for mutating Mission Control API calls."""

import json
import threading
import unittest
import urllib.error
import urllib.request

import tests.harness as h
from brain import board, events, http


class TestHttpMutationSecurity(unittest.TestCase):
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
        self.slug = h.fresh_workspace("http-security")
        trust = h.VAULT / ".trust"
        trust.mkdir(parents=True, exist_ok=True)
        (trust / "http-token").write_text("test-bearer-token\n", encoding="utf-8")

    def _post(self, payload, token=None, origin=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if origin is not None:
            headers["Origin"] = origin
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/tasks",
            data=json.dumps(payload).encode("utf-8"), method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()

    def _task_payload(self):
        return {"title": "Protected task", "workspace": self.slug, "agent": "claude"}

    def test_post_without_token_is_unauthorized(self):
        status, _ = self._post(self._task_payload())
        self.assertEqual(401, status)

    def test_post_with_bad_token_is_unauthorized(self):
        status, _ = self._post(self._task_payload(), token="wrong-token")
        self.assertEqual(401, status)

    def test_good_token_with_foreign_origin_is_forbidden(self):
        status, _ = self._post(self._task_payload(), token="test-bearer-token",
                               origin="https://evil.example")
        self.assertEqual(403, status)

    def test_good_token_with_allowed_origin_persists_mutation(self):
        status, data = self._post(self._task_payload(), token="test-bearer-token",
                                  origin="http://localhost:3000")
        self.assertEqual(200, status)
        self.assertTrue(board.get_task(data["id"], self.slug))

    def test_good_token_without_origin_allows_local_cli(self):
        status, data = self._post(self._task_payload(), token="test-bearer-token")
        self.assertEqual(200, status)
        self.assertTrue(board.get_task(data["id"], self.slug))


if __name__ == "__main__":
    unittest.main()
