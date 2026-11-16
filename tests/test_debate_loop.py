# -*- coding: utf-8 -*-
"""_run must always return, even when an orphaned grandchild holds the pipes.

Windows forensics (2026-11-15): a timeout-killed probe wrapper left a
grandchild alive holding the stdout/stderr pipe handles, and subprocess's
internal communicate() blocked forever. Every wait in this test is bounded,
so a regression cannot hang the suite.
"""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import tests.harness as h  # noqa: F401
from brain import debate_loop

# The grandchild writes its pid to argv[1] and then sleeps; it inherits the
# child's stdout/stderr (the pipe write end) and outlives any direct-child
# kill. This is the freebuff.exe shape from the incident.
_GRANDCHILD = ("import os, sys, time; "
               "open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(300)")
_CHILD = (
    "import subprocess, sys, time\n"
    "subprocess.Popen([sys.executable, '-c', %r, sys.argv[1]])\n"
    "time.sleep(300)\n" % _GRANDCHILD
)


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"],
                             capture_output=True, text=True, timeout=15)
        return f" {pid} " in out.stdout or out.stdout.rstrip().endswith(str(pid))
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def _reap(pid: int) -> None:
    """Best-effort cleanup; also proves whether the fix already killed it."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                           capture_output=True, timeout=15)
        else:
            os.kill(pid, 9)
    except (OSError, subprocess.SubprocessError):
        pass


class RunTimeoutOrphan(unittest.TestCase):
    def test_returns_within_timeout_grace_despite_pipe_orphan(self):
        with tempfile.TemporaryDirectory() as td:
            child = os.path.join(td, "child.py")
            pidfile = os.path.join(td, "gc.pid")
            with open(child, "w", encoding="utf-8") as f:
                f.write(_CHILD)

            start = time.monotonic()
            code, out, err = debate_loop._run([sys.executable, child, pidfile],
                                              None, 2)
            elapsed = time.monotonic() - start

            # _run must come back at all: the old code hung forever here.
            self.assertEqual(code, 124)
            self.assertLess(elapsed, 20, "timeout must be bounded by grace")

            # And the tree kill must have taken the grandchild with it.
            gc_pid = None
            for _ in range(20):  # bounded: <= 2s for the pid file
                try:
                    gc_pid = int(open(pidfile).read())
                    break
                except (OSError, ValueError):
                    time.sleep(0.1)
            if gc_pid is None:
                self.fail("grandchild never wrote its pid file")
            deadline = time.monotonic() + 3
            while _pid_alive(gc_pid) and time.monotonic() < deadline:
                time.sleep(0.2)
            was_alive = _pid_alive(gc_pid)
            _reap(gc_pid)
            self.assertFalse(was_alive,
                             f"grandchild {gc_pid} survived the tree kill")


# The launcher shape: a wrapper that spawns the real CLI as a grandchild
# (inheriting the pipe handles) and exits 0 immediately. The tree kill
# cannot reach the grandchild from a dead parent, so _run must decide on
# its own that a timed-out run is a timeout. The grandchild sleeps only
# ~60s so a leaked orphan is harmless; the test reaps it.
_GC_60 = ("import os, sys, time; "
          "open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)")
_LAUNCHER = (
    "import subprocess, sys\n"
    "subprocess.Popen([sys.executable, '-c', %r, sys.argv[1]])\n" % _GC_60
)


class RunTimeoutLauncherExited(unittest.TestCase):
    def test_timeout_returns_124_even_when_launcher_exits_zero(self):
        with tempfile.TemporaryDirectory() as td:
            child = os.path.join(td, "launcher.py")
            pidfile = os.path.join(td, "gc.pid")
            with open(child, "w", encoding="utf-8") as f:
                f.write(_LAUNCHER)

            start = time.monotonic()
            code, out, err = debate_loop._run([sys.executable, child, pidfile],
                                              None, 2)
            elapsed = time.monotonic() - start

            self.assertEqual(code, 124,
                             "a timed-out run must never look healthy, even "
                             "when the direct child exited 0")
            self.assertLess(elapsed, 20, "timeout must be bounded by grace")

            # Clean up our own orphan: the tree kill cannot reach a
            # grandchild whose parent is gone (bounded: <= 2s for pid file).
            gc_pid = None
            for _ in range(20):
                try:
                    gc_pid = int(open(pidfile).read())
                    break
                except (OSError, ValueError):
                    time.sleep(0.1)
            if gc_pid is None:
                self.fail("grandchild never wrote its pid file")
            _reap(gc_pid)


class ProbeEchoImmunity(unittest.TestCase):
    """probe_seat (t-20261115-33fb3e): a CLI whose model is blocked can still
    echo the probe prompt verbatim, and the probe prompt contains the marker.
    Health must be decided by something an echo cannot satisfy: the seat is
    asked to reproduce a per-probe nonce in UPPERCASE, so the echoed
    lowercase prompt never matches. Real subprocesses throughout; _run is
    not mocked.
    """

    _GOOD = (
        "import re, sys\n"
        "t = re.search(r'SEAT_OK-[0-9a-f]+', sys.argv[-1]).group(0)\n"
        "sys.stdout.write(t.upper())\n"  # a compliant model uppercases the token
    )
    _ECHO = "import sys; sys.stdout.write(sys.argv[-1])\n"  # blocked-model shape

    def _probe(self, td: str, name: str, source: str) -> debate_loop.Seat:
        script = os.path.join(td, name)
        with open(script, "w", encoding="utf-8") as f:
            f.write(source)
        with mock.patch.object(debate_loop, "_argv_binary",
                               return_value=sys.executable), \
             mock.patch.object(debate_loop, "_argv_for",
                               return_value=[sys.executable, script]):
            return debate_loop.probe_seat("gemini", "reviewer")

    def test_prompt_echo_is_not_healthy(self):
        with tempfile.TemporaryDirectory() as td:
            seat = self._probe(td, "echo.py", self._ECHO)
        self.assertFalse(seat.healthy,
                         "an echo of the probe prompt must not read healthy")

    def test_marker_nonce_answer_is_healthy(self):
        with tempfile.TemporaryDirectory() as td:
            seat = self._probe(td, "good.py", self._GOOD)
        self.assertTrue(seat.healthy,
                        "a genuine uppercase nonce answer must read healthy")


if __name__ == "__main__":
    unittest.main()
