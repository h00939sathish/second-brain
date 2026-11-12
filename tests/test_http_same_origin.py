# -*- coding: utf-8 -*-
"""P0 audit H: served-mode dashboard must be able to mutate.

`brain serve` puts the API and the SPA on one origin, so a browser posts with
`Origin: http://127.0.0.1:<port>`. Those requests were refused while foreign
origins with a stolen token were not the only thing refused: the served page
also had no credential at all. These tests pin the same-origin rule and the
loopback session-cookie credential.
"""

import json
import threading
import unittest
import urllib.error
import urllib.request

import tests.harness as h
from brain import board, http


class TestHttpSameOrigin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = h.TrackedHTTPServer(("127.0.0.1", 0), http.Handler)
        cls.port = cls.server.server_address[1]
        cls.host_origin = f"http://127.0.0.1:{cls.port}"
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
        self.slug = h.fresh_workspace("same-origin")
        trust = h.VAULT / ".trust"
        trust.mkdir(parents=True, exist_ok=True)
        (trust / "http-token").write_text("test-bearer-token\n", encoding="utf-8")

    def _url(self, path="/api/tasks"):
        return f"http://127.0.0.1:{self.port}{path}"

    def _request(self, method, payload=None, path="/api/tasks", token=None,
                 origin=None, cookie=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if origin is not None:
            headers["Origin"] = origin
        if cookie is not None:
            headers["Cookie"] = cookie
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self._url(path), data=data, method=method,
                                     headers=headers)
        try:
            with urllib.request.urlopen(req) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()

    def _task_payload(self):
        return {"title": "Same-origin task", "workspace": self.slug}

    def test_foreign_origin_refused_even_with_valid_token(self):
        status, body = self._request("POST", payload=self._task_payload(),
                                     token="test-bearer-token",
                                     origin="http://evil.invalid")
        self.assertEqual(403, status)
        self.assertEqual("origin is not allowed", body["error"])

    def test_origin_equal_to_host_is_accepted_for_browser_csrf_check(self):
        status, body = self._request("POST", payload=self._task_payload(),
                                     token="test-bearer-token",
                                     origin=self.host_origin)
        self.assertEqual(200, status)
        self.assertTrue(board.get_task(body["id"], self.slug))

    def test_same_origin_without_credentials_names_the_missing_check(self):
        status, body = self._request("POST", payload=self._task_payload(),
                                     origin=self.host_origin)
        self.assertEqual(401, status)
        self.assertIn("browser session", body["error"])

    def test_no_origin_still_works_with_token_only(self):
        status, body = self._request("POST", payload=self._task_payload(),
                                     token="test-bearer-token")
        self.assertEqual(200, status)
        self.assertTrue(board.get_task(body["id"], self.slug))

    def test_served_dashboard_flow_session_then_mutate_and_delete(self):
        # GET /api/session issues the loopback cookie the SPA then sends back.
        session = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        with session.open(self._url("/api/session")) as response:
            self.assertEqual(200, response.status)
        req = urllib.request.Request(
            self._url(), data=json.dumps(self._task_payload()).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "Origin": self.host_origin})
        with session.open(req) as response:
            status = response.status
            body = json.loads(response.read().decode("utf-8"))
        self.assertEqual(200, status)
        self.assertTrue(board.get_task(body["id"], self.slug))
        req = urllib.request.Request(self._url(f"/api/tasks/{body['id']}"),
                                     method="DELETE",
                                     headers={"Origin": self.host_origin})
        with session.open(req) as response:
            delete_status = response.status
            delete_body = json.loads(response.read().decode("utf-8"))
        self.assertEqual(200, delete_status)
        self.assertEqual(body["id"], delete_body["deleted"])
        self.assertFalse(board.get_task(body["id"], self.slug))


if __name__ == "__main__":
    unittest.main()
