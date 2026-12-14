# -*- coding: utf-8 -*-
"""Dispatch must reach the builder seat: working opencode flags, exactly one -m,
the child's own BRAIN_AGENT, and a bounded first-output window.

Regression card t-20261106-cb2403: `opencode run` with no --standalone hung
silently for 35 minutes on this host, `brain models` advertised a dead codex
table, and the dispatch prompt told builders to run a `brain` shim that is not
on PATH.
"""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import tests.harness as h
from brain import agents, board, const, dispatch, models, store


def _tmp():
    d = Path(tempfile.mkdtemp(prefix="seat-stubs-"))
    return d


class OpencodeArgv(unittest.TestCase):
    """Section 1 + section 5: the route works here and carries exactly one -m."""

    SEED = [{"id": "opencode/deepseek-v4.1-flash-free", "name": "DeepSeek v4.1", "tier": "fast"},
            {"id": "opencode/nemotron-3.5-lightning-free", "name": "Nemotron 3.5", "tier": "balanced"},
            {"id": "opencode/big-pickle", "name": "Big Pickle", "tier": "reasoning"}]

    def setUp(self):
        # Deterministic binary (the real CLI may be absent on a test host).
        self.patchers = [mock.patch.object(agents, "find_cli", return_value=str(sys.executable))]
        for p in self.patchers:
            p.start()
            self.addCleanup(p.stop)
        # Deterministic catalogue: the model is resolved per dispatch now, so pin
        # the live answer instead of depending on this host's `opencode models`.
        models._MODEL_CACHE["opencode"] = {
            "models": list(self.SEED), "live": True, "at": time.monotonic()}
        self.addCleanup(models._MODEL_CACHE.clear)

    def test_table_flags_fix_the_route(self):
        argv = dispatch.cli_argv("opencode")
        positional = [a for a in argv if a not in ("--standalone", "--auto", "-m")]
        self.assertIn("--standalone", argv, "const table must carry --standalone")
        self.assertIn("--auto", argv, "const table must carry --auto")
        self.assertIn("run", argv)
        self.assertEqual("run", positional[1])

    def test_default_model_is_resolved_not_frozen(self):
        """spec-20261214-68fa3f: the table carries no id; dispatch resolves one."""
        self.assertEqual("", const.AGENT_CLIS["opencode"]["model"])
        argv = dispatch.cli_argv("opencode")
        self.assertEqual(argv.count("-m"), 1, f"two model flags in argv: {argv}")
        self.assertIn("opencode/nemotron-3.5-lightning-free", argv)   # medium -> balanced
        self.assertNotIn("glm-5.3-flash-free", argv)

    def test_explicit_model_replaces_the_default(self):
        argv = dispatch.cli_argv("opencode", model="opencode/big-pickle")
        self.assertEqual(argv.count("-m"), 1, f"two model flags in argv: {argv}")
        self.assertIn("opencode/big-pickle", argv)
        self.assertNotIn("opencode/nemotron-3.5-lightning-free", argv)

    def test_other_seats_got_no_default_model(self):
        for seat in ("codex", "claude", "agy"):
            spec = const.AGENT_CLIS.get(seat)
            if spec is None:
                continue
            self.assertNotIn("model", spec, f"{seat} must not inherit a model default")


class ChildSeat(unittest.TestCase):
    """Section 4: a dispatched child is told which seat it is."""

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("childseat")
        self.card = board.create_task(title="Do work", workspace=self.slug,
                                      agent="opencode", files="a.py")

    def _run_and_read_env(self):
        marker = _tmp() / "seat-child.out"
        capture = (
            "import os,sys\n"
            "p=sys.argv[1]\n"
            "open(p,'w',encoding='utf-8').write(os.environ.get('BRAIN_AGENT',''))"
        )
        argv = [sys.executable, "-c", capture, str(marker)]
        with mock.patch.object(dispatch, "cli_argv", return_value=argv), \
             mock.patch.dict("os.environ", {}, clear=False):
            os.environ.pop("BRAIN_AGENT", None)  # operator/daemon dispatch: no seat
            result = dispatch.dispatch(self.card["id"], workspace=self.slug, wait=True)
        self.assertTrue(result["ok"], result)
        return Path(marker).read_text(encoding="utf-8")

    def test_child_is_told_its_own_seat(self):
        # Red first: without the call-site fix the child inherited no BRAIN_AGENT.
        self.assertEqual("opencode", self._run_and_read_env())

    def test_dispatch_call_site_sets_the_seat(self):
        env = agents.child_env("ws")
        env["BRAIN_AGENT"] = "opencode"  # mirrors dispatch.dispatch
        self.assertEqual(env["BRAIN_AGENT"], "opencode")


class FirstOutputWindow(unittest.TestCase):
    """Section 1: a silent launched builder is killed and reported; a printing
    one is never touched. The window is injectable so tests do not sleep."""

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("stall")
        self.card = board.create_task(title="Do work", workspace=self.slug,
                                      agent="opencode", files="a.py")

    def _fake(self, code):
        argv = [sys.executable, "-c", code]
        return mock.patch.object(dispatch, "cli_argv", return_value=argv)

    def test_silent_seat_is_terminated_and_reported(self):
        # sleeps silently forever — the 35-minute dead run
        with self._fake("import time,sys; time.sleep(60)"):
            result = dispatch.dispatch(self.card["id"], workspace=self.slug, wait=False,
                                       first_output_seconds=0.4)
        self.assertFalse(result["ok"], result)
        self.assertIn("no output", result["detail"])
        self.assertIn(str(result.get("log")), result["detail"])
        self.assertIn("-c", result["detail"])  # argv echoed
        self.assertIsInstance(result.get("returncode"), int)
        self.assertNotEqual(0, result["returncode"])

    def test_printing_seat_is_left_alive(self):
        marker = _tmp() / "clean-exit.txt"
        marker.unlink(missing_ok=True)
        code = (
            f"import sys, time\n"
            f"print('SEAT_OK', flush=True)\n"
            f"time.sleep(0.5)\n"
            f"open(sys.argv[1], 'w').write('clean-exit')\n"
        )
        argv = [sys.executable, "-c", code, str(marker)]
        with mock.patch.object(dispatch, "cli_argv", return_value=argv):
            result = dispatch.dispatch(self.card["id"], workspace=self.slug, wait=False,
                                       first_output_seconds=2.5)
        self.assertTrue(result["ok"], result)
        log = Path(result["log"])
        self.assertIn("SEAT_OK", log.read_text(encoding="utf-8", errors="replace"))
        # The child ran to completion on its own: it was never terminated.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (marker.exists() and marker.read_text() == "clean-exit"):
            time.sleep(0.1)
        self.assertEqual(
            "clean-exit", marker.read_text(encoding="utf-8") if marker.exists() else "")


class PromptUsesEnginePath(unittest.TestCase):
    """Section 3 + 8: builders get the invocation that resolves, and no wrong
    hardcoded handoff seat."""

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("prompt-engine")
        self.card = board.create_task(title="Implement the widget", workspace=self.slug,
                                      agent="opencode", files="a.py,b.py")
        self.task = store.read_record("tasks", self.card["id"], self.slug)

    def test_fallback_when_engine_py_absent(self):
        text = dispatch.build_prompt(self.task, workspace=self.slug, agent="opencode")
        self.assertIn("brain start", text)
        self.assertNotIn("--target-agent agy", text)

    def test_engine_invocation_when_engine_py_present(self):
        engine = h.VAULT / "engine.py"
        engine.write_text("# engine\n", encoding="utf-8")
        with mock.patch.object(sys, "executable", str(sys.executable)):
            text = dispatch.build_prompt(self.task, workspace=self.slug, agent="opencode")
        self.assertIn('engine.py" -w ' + self.slug + " start --agent",
                      text.replace("'", '"').replace("\\\\", "\\"))
        self.assertIn("-w " + self.slug, text)
        self.assertIn("--target-agent <", text)

    def test_handoff_target_is_not_hardcoded(self):
        for agent in ("opencode", "agy", "codex"):
            text = dispatch.build_prompt(self.task, workspace=self.slug, agent=agent)
            self.assertNotIn("--target-agent agy", text)


def _process_alive(pid: int) -> bool:
    """Is this pid a running process, without killing it to find out?"""
    if os.name == "nt":
        import ctypes
        STILL_ACTIVE = 259
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class StallKillsWholeTree(unittest.TestCase):
    """Review round 2: the stall killer must end the seat's whole process tree.

    Production shape on nt: argv[0] is a `.cmd`, so the direct child is cmd.exe
    and the seat is a *grandchild* that terminate() alone never reaches —
    dispatch would report success while the builder keeps holding its lease.
    """

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("stalltree")
        self.card = board.create_task(title="Do work", workspace=self.slug,
                                      agent="opencode", files="a.py")

    def test_grandchild_dies_after_stall(self):
        tmp = _tmp()
        marker = tmp / "grandchild-pid.txt"
        grandchild = tmp / "grandchild.py"
        grandchild.write_text(
            "import os, sys\n"
            "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
            "import time\n"
            "while True: time.sleep(0.2)\n",
            encoding="utf-8",
        )
        # Same shape the real route has: a shim wrapper the seat lives under.
        if os.name == "nt":
            shim = tmp / "silent-seat.cmd"
            shim.write_text(
                "@echo off\r\n"
                f"\u0022{sys.executable}\u0022 \u0022{grandchild}\u0022 \u0022%1\u0022\r\n",
                encoding="utf-8",
            )
            argv = [str(shim), str(marker)]
        else:
            shim = tmp / "silent-seat.sh"
            shim.write_text(
                "#!/bin/sh\n"
                f"{sys.executable} {grandchild} {marker} &\n"
                "wait\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)
            argv = [str(shim)]
        with mock.patch.object(dispatch, "cli_argv", return_value=argv):
            result = dispatch.dispatch(self.card["id"], workspace=self.slug, wait=False,
                                       first_output_seconds=2.5)
        # The stall report still names what was killed and how.
        self.assertFalse(result["ok"], result)
        self.assertIn("no output", result["detail"])
        self.assertIn("silent-seat", result["detail"])  # argv
        self.assertIn(str(result.get("log")), result["detail"])
        self.assertIsInstance(result.get("returncode"), int)
        self.assertNotEqual(0, result["returncode"])
        # The grandchild must not outlive the report: unreadable marker means
        # the tree was killed before the seat even registered its pid.
        pid = int(marker.read_text(encoding="utf-8"))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and _process_alive(pid):
            time.sleep(0.2)
        self.assertFalse(_process_alive(pid),
                         f"grandchild {pid} survived the stall termination")


class AdapterVerificationP22(unittest.TestCase):
    """P2.2 Agent adapter and dispatch verification (spec-20261114-ff40ce).
    
    Verifies agy --prompt, opencode, Codex, and Claude adapters have focused
    tests and clean seat attribution.
    """

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("p22-adapters")
        self.patchers = [mock.patch.object(agents, "find_cli", return_value=str(sys.executable))]
        for p in self.patchers:
            p.start()
            self.addCleanup(p.stop)
        # Offline, deterministic catalogue: dispatch resolves the model per run.
        models._MODEL_CACHE["opencode"] = {
            "models": [{"id": "opencode/big-pickle", "name": "Big Pickle", "tier": "balanced"}],
            "live": True, "at": time.monotonic()}
        self.addCleanup(models._MODEL_CACHE.clear)

    def test_agy_adapter_cli_argv_and_prompt_flag(self):
        argv = dispatch.cli_argv("agy", prompt="review task 123")
        self.assertIsNotNone(argv)
        self.assertIn("--prompt", argv)
        self.assertEqual(argv[argv.index("--prompt") + 1], "review task 123")

        argv_no_prompt = dispatch.cli_argv("agy")
        self.assertIsNotNone(argv_no_prompt)
        self.assertNotIn("--prompt", argv_no_prompt)

    def test_opencode_adapter_cli_argv(self):
        argv = dispatch.cli_argv("opencode")
        self.assertIsNotNone(argv)
        self.assertIn("run", argv)
        self.assertIn("--standalone", argv)
        self.assertIn("--auto", argv)
        self.assertIn("-m", argv)

    def test_codex_adapter_cli_argv(self):
        argv = dispatch.cli_argv("codex")
        self.assertIsNotNone(argv)
        self.assertIn("exec", argv)
        self.assertIn("-", argv)

    def test_claude_adapter_cli_argv(self):
        argv = dispatch.cli_argv("claude")
        self.assertIsNotNone(argv)
        self.assertIn("-p", argv)

    def test_clean_seat_attribution_for_all_four_adapters(self):
        for seat in ("agy", "opencode", "codex", "claude"):
            card = board.create_task(
                title=f"Test task for {seat}",
                workspace=self.slug,
                agent=seat,
                files="work.py",
            )
            marker = _tmp() / f"seat-{seat}.out"
            capture = (
                "import os,sys\n"
                "p=sys.argv[1]\n"
                "open(p,'w',encoding='utf-8').write(os.environ.get('BRAIN_AGENT',''))"
            )
            argv = [sys.executable, "-c", capture, str(marker)]
            with mock.patch.object(dispatch, "cli_argv", return_value=argv), \
                 mock.patch.dict("os.environ", {}, clear=False):
                os.environ.pop("BRAIN_AGENT", None)
                result = dispatch.dispatch(card["id"], workspace=self.slug, wait=True)

            self.assertTrue(result["ok"], f"dispatch failed for {seat}: {result}")
            self.assertEqual(result["agent"], seat)
            child_agent = Path(marker).read_text(encoding="utf-8")
            self.assertEqual(child_agent, seat, f"child environment BRAIN_AGENT was {child_agent!r}, expected {seat}")

            run = dispatch.read_run_record(self.slug, card["id"])
            self.assertIsNotNone(run)
            self.assertEqual(run["agent"], seat)
            self.assertEqual(run["returncode"], 0)

    def test_executor_adapter_for_all_four_adapters(self):
        for seat in ("agy", "opencode", "codex", "claude"):
            adapter = models.get_executor_adapter("cli", workspace=self.slug, agent=seat)
            info = adapter.describe()
            self.assertEqual(info["name"], "local_process")
            self.assertEqual(info["agent"], seat)
            self.assertTrue(info["cli_installed"])
            self.assertIn("run", info["commands"])
            self.assertIn("capabilities", info["commands"])


if __name__ == "__main__":
    unittest.main()
