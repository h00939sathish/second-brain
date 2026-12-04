import http.client
import http.server
import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from unittest import mock

import tests.harness as h
from brain import board, broker, dispatch, http as http_mod


class _EchoHandler(http.server.BaseHTTPRequestHandler):
    seen_headers = {}
    seen_path = ""
    redirect_mode = False

    def do_GET(self):
        if type(self).redirect_mode:
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/leak")
            self.end_headers()
            return
        type(self).seen_headers = {k.lower(): v for k, v in self.headers.items()}
        type(self).seen_path = self.path
        self.send_response(200)
        self.send_header("Set-Cookie", "upstream=leak")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, *_args):
        pass


class BrokerTests(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        _EchoHandler.redirect_mode = False
        self.upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EchoHandler)
        self.up_thread = threading.Thread(target=self.upstream.serve_forever, daemon=True)
        self.up_thread.start()
        up_url = f"http://127.0.0.1:{self.upstream.server_address[1]}/v1"
        broker.register_integration("echo", base_url=up_url, auth_mode="bearer",
                                    secret_value="real-api-key-999")
        self.brk = broker.IntegrationBroker()
        self.brk.start()

    def tearDown(self):
        dispatch.set_active_broker(None)
        self.brk.stop()
        self.upstream.shutdown()
        self.upstream.server_close()

    def test_capability_token_proxies_injects_auth_and_strips_cookies(self):
        tok = self.brk.grant("worker-1", ["echo"])
        req = urllib.request.Request(
            f"{self.brk.url}/i/echo/items?x=1",
            headers={"Authorization": f"Bearer {tok}", "Cookie": "bad=1"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIsNone(resp.headers.get("Set-Cookie"))
        self.assertEqual(body, '{"ok":true}')
        self.assertEqual(_EchoHandler.seen_path, "/v1/items?x=1")
        self.assertEqual(_EchoHandler.seen_headers.get("authorization"), "Bearer real-api-key-999")
        self.assertNotIn("cookie", _EchoHandler.seen_headers)

        req_list = urllib.request.Request(f"{self.brk.url}/i",
                                          headers={"X-Brain-Broker-Token": tok})
        with urllib.request.urlopen(req_list, timeout=5) as resp:
            self.assertEqual(json.loads(resp.read().decode("utf-8")), {"integrations": ["echo"]})

    def test_blocks_traversal_ungranted_and_manual_redirects(self):
        tok = self.brk.grant("worker-1", ["other"])
        for bad_url in (
            f"{self.brk.url}/i/echo/items",
            f"{self.brk.url}/i/other/..%2Fetc%2Fpasswd",
        ):
            req = urllib.request.Request(bad_url, headers={"X-Brain-Broker-Token": tok})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertIn(ctx.exception.code, (400, 403, 404))

        _EchoHandler.redirect_mode = True
        tok_echo = self.brk.grant("worker-2", ["echo"])
        parsed = urlsplit(self.brk.url)
        conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
        try:
            conn.request("GET", "/i/echo/items", headers={"X-Brain-Broker-Token": tok_echo})
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 302)
        finally:
            conn.close()

    def test_dispatch_injects_broker_env_and_cli_never_echoes_secret(self):
        code, out, _err = h.run("integration", "list", "--json")
        self.assertEqual(code, 0)
        self.assertNotIn("real-api-key-999", out)

        task = board.create_task("Use broker", workspace="global", agent="codex")
        dispatch.set_active_broker(self.brk)
        real_popen = dispatch.subprocess.Popen
        captured_env = {}
        spawned = []

        def spy_popen(argv, *args, **kwargs):
            proc = real_popen(argv, *args, **kwargs)
            if argv and argv[0] == sys.executable:
                captured_env.update(kwargs.get("env") or {})
                spawned.append(proc)
            return proc

        with mock.patch.object(dispatch, "cli_argv",
                               return_value=[sys.executable, "-c", "print('ok', flush=True)"]), \
             mock.patch.object(dispatch.subprocess, "Popen", side_effect=spy_popen):
            res = dispatch.dispatch(task["id"], agent="codex", workspace="global",
                                    first_output_seconds=5, self_lock=True)
        for proc in spawned:
            proc.wait(timeout=5)
        self.assertTrue(res["ok"])
        self.assertEqual(captured_env.get("BRAIN_BROKER_URL"), self.brk.url)
        self.assertTrue(captured_env.get("BRAIN_BROKER_TOKEN"))
        self.assertNotIn("real-api-key-999", json.dumps(captured_env))

        broker_file = dispatch.run_dir("global") / f"{task['id']}.broker.json"
        self.assertTrue(broker_file.is_file())
        broker_data = json.loads(broker_file.read_text(encoding="utf-8"))
        self.assertEqual(broker_data["url"], self.brk.url)
        self.assertEqual(broker_data["integrations"], ["echo"])
        self.assertNotIn("real-api-key-999", json.dumps(broker_data))

    def test_http_integrations_endpoint_never_leaks_secret(self):
        http_mod.ensure_token()
        srv = h.TrackedHTTPServer(("127.0.0.1", 0), http_mod.Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/api/integrations"
            with urllib.request.urlopen(url, timeout=5) as resp:
                body = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 200)
                self.assertNotIn("real-api-key-999", body)
                parsed = json.loads(body)
                self.assertEqual(parsed["integrations"][0]["id"], "echo")
        finally:
            srv.shutdown()
            h.drain(srv)
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
