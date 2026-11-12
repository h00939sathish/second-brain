# -*- coding: utf-8 -*-
"""`brain serve --print-token-path` must print the path AND serve (card C req 9).

It used to `return 0` right after printing, so running the combined form reported
success while nothing was bound to the port - an outage that looked like success.
"""

import io
import socket
import threading
import time
import unittest
from contextlib import redirect_stdout

import tests.harness as h
from brain import cli, http


class TestPrintTokenPathStillServes(unittest.TestCase):
    def setUp(self):
        h.reset_vault()

    def test_print_token_path_still_serves(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()

        captured = []
        orig = http.ThreadingHTTPServer

        def factory(*args, **kwargs):
            server = orig(*args, **kwargs)
            captured.append(server)
            return server

        http.ThreadingHTTPServer = factory
        self.addCleanup(setattr, http, "ThreadingHTTPServer", orig)

        args = cli.build_parser().parse_args(
            ["serve", "--print-token-path", "--port", str(port)])
        fossil = io.StringIO()

        def run_serve():
            with redirect_stdout(fossil):
                cli.cmd_serve(args, cli.Out(), {})

        thread = threading.Thread(target=run_serve, daemon=True)
        thread.start()
        try:
            for _ in range(60):
                try:
                    client = socket.create_connection(("127.0.0.1", port), timeout=1)
                    client.close()
                    break
                except OSError:
                    time.sleep(0.05)
            else:
                self.fail("nothing accepted a connection on "
                          f"{port} for `serve --print-token-path`")
            self.assertTrue(captured, "token path was printed but the server was never "
                                      "constructed")
            self.assertEqual(captured[0].server_address[1], port)
        finally:
            if captured:
                captured[0].shutdown()
                captured[0].server_close()
            thread.join(5)
            self.assertFalse(thread.is_alive(), "serve thread did not stop")


if __name__ == "__main__":
    unittest.main()
