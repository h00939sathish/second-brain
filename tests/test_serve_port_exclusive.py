# -*- coding: utf-8 -*-
"""W1c (spec-20261105-bc94bc): one port, one listener; shared session credential;
swallowed client aborts; scope-honest list endpoints.

Everything here binds an ephemeral in-process port — nothing touches 8000 or any
live serve process.
"""

import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager, redirect_stderr
from http.cookies import SimpleCookie
from pathlib import Path

import tests.harness as h
from brain import board, http

VAULT = h.VAULT
ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "engine.py"

# Endpoints whose backing read silently answered a registry-default scope when
# no scope was passed (requirement 4).
SCOPED_LIST_ENDPOINTS = (
    "/api/tasks", "/api/specs", "/api/goals", "/api/graph", "/api/agents",
    "/api/claims", "/api/recall", "/api/context", "/api/notes", "/api/squad",
    "/api/seats",
)


def _get(url, cookie=None, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    if cookie:
        req.add_header("Cookie", cookie)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.headers, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.headers, exc.read().decode("utf-8")
        finally:
            exc.close()


@contextmanager
def _stderr():
    buf = io.StringIO()
    with redirect_stderr(buf):
        yield buf


def _post(url, payload, origin=None, cookie=None, token=None):
    headers = {"Content-Type": "application/json"}
    if origin:
        headers["Origin"] = origin
    if cookie:
        headers["Cookie"] = cookie
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.read().decode("utf-8")
        finally:
            exc.close()


def _serve_subprocess(timeout=30):
    """A real serve process on an ephemeral port; returns (proc, port)."""
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    env = dict(os.environ)
    proc = subprocess.Popen(
        [sys.executable, str(ENGINE), "serve", "--port", str(port)],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + timeout
    while True:
        try:
            status, _, _ = _get(f"http://127.0.0.1:{port}/api/health")
            if status == 200:
                return proc, port
        except (urllib.error.URLError, ConnectionError, OSError):
            pass
        if proc.poll() is not None or time.monotonic() > deadline:
            proc.kill()
            raise AssertionError(f"serve subprocess on {port} never came up")
        time.sleep(0.1)


def _cookie_of(headers):
    jar = SimpleCookie()
    jar.load(headers.get("Set-Cookie", ""))
    return jar.get("brain_session").value if jar.get("brain_session") else ""


class TestOnePortOneListener(unittest.TestCase):
    """Requirement 1: a second serve on a busy port refuses, naming the port."""

    def test_second_serve_on_busy_port_refuses(self):
        probe = socket.socket()
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # like stdlib serve
        try:
            probe.bind(("127.0.0.1", 0))
            probe.listen(1)
            port = probe.getsockname()[1]
            code = []
            with _stderr() as err:
                thread = threading.Thread(
                    target=lambda: code.append(
                        http.main(port=port, host="127.0.0.1")), daemon=True)
                thread.start()
                thread.join(timeout=15)
            self.assertFalse(
                thread.is_alive(),
                f"second brain serve bound alongside the first listener on "
                f"127.0.0.1:{port} instead of refusing")
            self.assertEqual([1], code)
            self.assertIn(f"127.0.0.1:{port}", err.getvalue())
            self.assertIn("already", err.getvalue())
        finally:
            probe.close()


class TestSessionCredentialCrossProcess(unittest.TestCase):
    """Requirement 2: what process A issued, process B honours."""

    @classmethod
    def setUpClass(cls):
        cls.first, cls.port_a = _serve_subprocess()
        cls.second, cls.port_b = _serve_subprocess()
        cls.procs = [cls.first, cls.second]

    @classmethod
    def tearDownClass(cls):
        for proc in (cls.first, cls.second):
            proc.terminate()
            proc.wait(timeout=10)

    def cookie_for(self, port):
        status, headers, _ = _get(f"http://127.0.0.1:{port}/api/session")
        self.assertEqual(200, status)
        return _cookie_of(headers)

    def test_cookie_issued_by_one_process_is_the_same_secret_on_the_other(self):
        got_a = self.cookie_for(self.port_a)
        got_b = self.cookie_for(self.port_b)
        self.assertTrue(got_a)
        self.assertEqual(got_a, got_b)

    def test_cookie_issued_by_first_process_authenticates_against_second(self):
        cookie = self.cookie_for(self.port_a)
        slug = h.fresh_workspace("w1c-cookie")
        status, body = _post(
            f"http://127.0.0.1:{self.port_b}/api/tasks",
            {"title": "cross-process cookie", "workspace": slug, "agent": "opencode"},
            origin=f"http://127.0.0.1:{self.port_b}", cookie=f"brain_session={cookie}")
        self.assertEqual(200, status, body)
        self.assertNotIn("session", body.lower().replace('"session": true', ""))


class TestSwallowedClientAbort(unittest.TestCase):
    """Requirement 3: an aborted client is one short line, not a traceback."""

    @classmethod
    def setUpClass(cls):
        cls.slug = h.fresh_workspace("w1c-abort")
        for i in range(280):
            board.create_task(title=f"abort filler {i}", workspace=cls.slug)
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

    def _abort_one_request(self):
        """Send a real request and abort mid-flight with a hard reset."""
        sock = socket.socket()
        try:
            sock.settimeout(10)
            sock.connect(("127.0.0.1", self.port))
            sock.sendall(
                f"GET /api/tasks?workspace={self.slug} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.port}\r\nConnection: close\r\n\r\n".encode())
            time.sleep(0.4)  # the server is now writing a >150KB body we never read
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                            b"\x01\x00\x00\x00\x00\x00\x00\x00")  # onoff=1, 0s
        finally:
            sock.close()

    def test_aborted_client_leaves_no_traceback_and_listener_alive(self):
        with _stderr() as err:
            for _ in range(3):
                self._abort_one_request()
            status, _, body = _get(f"http://127.0.0.1:{self.port}/api/health")
        self.assertEqual(200, status)
        self.assertIn('"ok": true', body)
        self.assertNotIn("Traceback", err.getvalue())


class TestListEndpointsRequireScope(unittest.TestCase):
    """Requirement 4: GET list endpoints without a scope must refuse, not lie."""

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
        self.slug = h.fresh_workspace("w1c-scope")

    def test_unscoped_list_requests_name_the_missing_parameter(self):
        for endpoint in SCOPED_LIST_ENDPOINTS:
            with self.subTest(endpoint=endpoint):
                status, _, body = _get(f"http://127.0.0.1:{self.port}{endpoint}")
                self.assertEqual(400, status, body)
                self.assertIn("workspace", body)
                self.assertIn("all=1", body)

    def test_scoped_and_all_scoped_list_requests_still_answer(self):
        for endpoint in SCOPED_LIST_ENDPOINTS:
            for query in (f"?workspace={self.slug}", "?all=1"):
                with self.subTest(endpoint=endpoint, query=query):
                    status, _, body = _get(
                        f"http://127.0.0.1:{self.port}{endpoint}{query}")
                    self.assertEqual(200, status, body)


if __name__ == "__main__":
    unittest.main()
