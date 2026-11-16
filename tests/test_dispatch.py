# -*- coding: utf-8 -*-
"""Dispatch must be platform-neutral, and must never spawn a real agent in tests."""

import pathlib
import sys
import textwrap
import threading
import time
import unittest
from unittest import mock

import tests.harness as h
from brain import agents, board, const, coordination, daemon, dispatch, store
from brain.paths import lock, lock_status


class Portability(unittest.TestCase):
    def test_every_cli_spec_has_bins_and_args(self):
        for name, spec in const.AGENT_CLIS.items():
            self.assertTrue(spec["bins"], name)
            self.assertIsInstance(spec["args"], tuple, name)

    def test_unknown_agent_has_no_argv(self):
        self.assertIsNone(dispatch.cli_argv("definitely-not-an-agent"))

    def test_known_agent_resolves_to_an_absolute_path_when_installed(self):
        argv = dispatch.cli_argv("opencode")
        if argv is None:
            self.skipTest("opencode not installed on this machine")
        self.assertTrue(argv[0].startswith("/") or ":" in argv[0])
        self.assertIn("run", argv)

    def test_agy_uses_prompt_argument_for_headless_dispatch(self):
        argv = dispatch.cli_argv("agy", prompt="wake P1")
        if argv is None:
            self.skipTest("agy not installed on this machine")
        self.assertIn("--prompt", argv)
        self.assertEqual(argv[argv.index("--prompt") + 1], "wake P1")

    def test_other_agents_keep_stdin_prompt_contract(self):
        argv = dispatch.cli_argv("claude", prompt="wake P1")
        if argv is None:
            self.skipTest("claude not installed on this machine")
        self.assertIn("-p", argv)
        self.assertNotIn("--prompt", argv)

    def test_no_shell_or_powershell_is_used(self):
        """The old dispatcher required pwsh.exe and .cmd shims, which do not exist here.

        The module docstring explains that history, so only the code is inspected.
        """
        with open(dispatch.__file__, encoding="utf-8") as handle:
            source = handle.read()
        code = source.split('"""', 2)[-1]
        self.assertNotIn("pwsh", code)
        self.assertNotIn("Get-Content", code)
        self.assertNotIn("codex.cmd", code)

    def test_child_env_pins_vault_and_workspace(self):
        env = agents.child_env("some-workspace")
        self.assertEqual(env["SECOND_BRAIN_VAULT"], str(h.VAULT))
        self.assertEqual(env["SECOND_BRAIN_WORKSPACE"], "some-workspace")
        self.assertIn(str(agents.shim_path().parent), env["PATH"])


class Prompt(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("prompt")
        spec = board.create_spec(title="Spec", spec="Constraints here.", workspace=self.slug)
        self.card = board.create_task(title="Implement the widget", workspace=self.slug,
                                     project="jarvis", agent="opencode",
                                     spec_id=spec["id"], files="a.py,b.py")
        self.task = store.read_record("tasks", self.card["id"], self.slug)

    def test_prompt_carries_task_spec_and_protocol(self):
        text = dispatch.build_prompt(self.task, workspace=self.slug, agent="opencode")
        self.assertIn(self.card["id"], text)
        self.assertIn("Implement the widget", text)
        self.assertIn("Constraints here.", text)      # linked spec is inlined
        self.assertIn("brain start", text)
        self.assertIn("a.py,b.py", text)
        self.assertIn("Workspace: " + self.slug, text)

    def test_reviewer_prompt_tells_it_to_close_the_card(self):
        text = dispatch.build_prompt(self.task, workspace=self.slug, agent="agy")
        self.assertIn("brain move", text)
        self.assertIn("done", text)

    def test_planner_prompt_forbids_bulk_edits(self):
        text = dispatch.build_prompt(self.task, workspace=self.slug, agent="codex")
        self.assertIn("spec-create", text)
        self.assertIn("Do not edit", text.replace("\n", " "))


class DispatchFlow(unittest.TestCase):
    """A stand-in interpreter stands in for an agent CLI: it consumes the prompt
    from stdin and exits 0, exactly what `cat` did on the unix host. It must be
    launchable on whatever host runs this file (`/bin/cat` made the whole flow
    unlaunchable on Windows), but the probes stay honest-path: they assert a
    good run works.""" 

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("flow")
        self.card = board.create_task(title="Do work", workspace=self.slug, agent="opencode",
                                     files="a.py")
        self.patcher = mock.patch.object(
            dispatch, "cli_argv",
            return_value=[sys.executable, "-c", "import sys; sys.stdin.read()"])
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_dispatch_opens_a_session_and_writes_a_run_record(self):
        result = dispatch.dispatch(self.card["id"], workspace=self.slug, wait=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["agent"], "opencode")
        session = store.read_record("sessions", result["session_id"], self.slug)
        self.assertEqual(session["fm"]["task_id"], self.card["id"])
        self.assertEqual(store.read_record("tasks", self.card["id"], self.slug)["fm"]["status"],
                         "running")

        run = dispatch.read_run_record(self.slug, self.card["id"])
        self.assertEqual(run["agent"], "opencode")
        self.assertEqual(run["returncode"], 0)

        from pathlib import Path
        prompt_text = Path(run["prompt"]).read_text(encoding="utf-8")
        # t-20261116-f48643: the auto-session exists before the prompt is built,
        # so the prompt hands it over and must not order a `brain start`.
        self.assertIn(run["session_id"], prompt_text)
        self.assertNotIn("brain start", prompt_text)

    def test_dispatch_passes_generated_prompt_to_cli_adapter(self):
        self.patcher.stop()
        seen = {}

        def fake_cli_argv(agent, prompt=None, model=""):
            seen["agent"] = agent
            seen["prompt"] = prompt
            return [sys.executable, "-c", "import sys; sys.stdin.read()"]

        with mock.patch.object(dispatch, "cli_argv", side_effect=fake_cli_argv):
            result = dispatch.dispatch(self.card["id"], workspace=self.slug, wait=True)

        self.assertTrue(result["ok"], result)
        self.assertEqual(seen["agent"], "opencode")
        self.assertIn(self.card["id"], seen["prompt"])

    def test_missing_cli_reports_instead_of_raising(self):
        self.patcher.stop()
        with mock.patch.object(dispatch, "cli_argv", return_value=None):
            result = dispatch.dispatch(self.card["id"], workspace=self.slug)
        self.assertFalse(result["ok"])
        self.assertIn("not found on PATH", result["detail"])

    def test_dispatch_of_a_review_card_does_not_demote_it(self):
        """Regression t-20261115-463281: the auto-session hook moved review -> running
        on a close-only turn (card already reviewed, nothing left to do)."""
        session_id = dispatch.dispatch(self.card["id"], workspace=self.slug,
                                       wait=True)["session_id"]
        coordination.end(session_id, workspace=self.slug)          # running -> review
        result = dispatch.dispatch(self.card["id"], workspace=self.slug, wait=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual("review",
                         store.read_record("tasks", self.card["id"], self.slug)["fm"]["status"])

    def test_dispatch_of_a_done_card_leaves_it_done(self):
        session_id = dispatch.dispatch(self.card["id"], workspace=self.slug,
                                       wait=True)["session_id"]
        coordination.end(session_id, workspace=self.slug, test_status="pytest: 1 passed")
        board.move(self.card["id"], "done", workspace=self.slug)
        result = dispatch.dispatch(self.card["id"], workspace=self.slug, wait=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual("done",
                         store.read_record("tasks", self.card["id"], self.slug)["fm"]["status"])

    def test_redispatched_card_reuses_its_session(self):
        first = dispatch.dispatch(self.card["id"], workspace=self.slug, wait=True)
        second = dispatch.dispatch(self.card["id"], workspace=self.slug, wait=True)
        self.assertEqual(first["session_id"], second["session_id"])
        sessions = [s for s in coordination.list_sessions(workspace=self.slug)
                    if str(s["fm"].get("task_id")) == self.card["id"]]
        self.assertEqual(len(sessions), 1)

    def test_auto_cycle_is_idle_on_an_empty_board(self):
        store.delete_record("tasks", self.card["id"], workspace=self.slug)
        result = daemon.auto_cycle(workspace=self.slug)
        self.assertEqual(result["action"], "idle")

    def test_auto_cycle_does_not_dispatch_a_card_that_is_already_in_flight(self):
        dispatch.dispatch(self.card["id"], workspace=self.slug, wait=True)  # leaves a session
        result = daemon.auto_cycle(workspace=self.slug)
        self.assertEqual(result["action"], "skip")
        self.assertIn("already in flight", result["detail"])

    def test_auto_cycle_dispatches_once_then_reports(self):
        coordination.end(dispatch.dispatch(self.card["id"], workspace=self.slug,
                                          wait=True)["session_id"], workspace=self.slug)
        daemon.clear_attempts(self.card["id"], self.slug)
        first = daemon.auto_cycle(workspace=self.slug)
        second = daemon.auto_cycle(workspace=self.slug)
        self.assertEqual(first["action"], "dispatch")
        self.assertEqual(second["action"], "skip")


class AutoSessionHandover(unittest.TestCase):
    """Regression t-20261116-f48643: dispatch opens the child's auto-session
    before the prompt is built, so the prompt must hand that session over. A
    prompt that orders `brain start` makes every child trip the lease conflict
    against the very leases dispatch reserved for it — by construction."""

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("autosess")
        self.card = board.create_task(title="Do work", workspace=self.slug,
                                      agent="opencode", files="a.py")
        self.engine = (pathlib.Path(dispatch.__file__).resolve().parent.parent
                       / "engine.py")
        self.report = h.VAULT / "autosess-report.txt"

    def test_first_protocol_step_runs_without_lease_conflict(self):
        """A stub CLI executes the prompt's first protocol step against the
        test vault: the step must succeed, not return a lease-conflict refusal."""
        stub = textwrap.dedent("""
            import os, pathlib, re, subprocess, sys, traceback
            report = pathlib.Path(os.environ["STUB_REPORT"])
            try:
                first = re.search(r"^  1\\. (.+)$", sys.stdin.read(), re.M).group(1)
                m = re.search(r"`brain ([^`]+)`", first)
                args = (m.group(1) if m else first).strip().split()
                assert args[0] == "brain", args
                proc = subprocess.run(
                    [sys.executable, os.environ["STUB_ENGINE"], "-w",
                     os.environ["STUB_WS"]] + args[1:],
                    capture_output=True, text=True, timeout=30,
                    stdin=subprocess.DEVNULL)
                report.write_text(
                    "STEP: " + first + "\\n" + proc.stdout + proc.stderr,
                    encoding="utf-8")
            except Exception:
                report.write_text("STUB-ERROR:\\n" + traceback.format_exc(),
                                  encoding="utf-8")
                raise
        """)
        argv = [sys.executable, "-c", stub]
        with mock.patch.object(dispatch, "cli_argv", return_value=argv), \
             mock.patch.dict("os.environ", {
                 "STUB_ENGINE": str(self.engine),
                 "STUB_WS": self.slug,
                 "STUB_REPORT": str(self.report),
             }):
            result = dispatch.dispatch(self.card["id"], workspace=self.slug,
                                       wait=True, timeout=60)
        self.assertTrue(result["ok"], result)

        report = self.report.read_text(encoding="utf-8")
        self.assertNotIn("lease conflict", report,
                         "the child's first protocol step was refused")
        self.assertNotIn("REFUSED", report)

        prompt_text = (pathlib.Path(
            dispatch.read_run_record(self.slug, self.card["id"])["prompt"]
        ).read_text(encoding="utf-8"))
        self.assertIn(result["session_id"], prompt_text)
        self.assertNotIn("brain start", prompt_text)


class VaultLockScope(unittest.TestCase):
    """The first-output watchdog must never hold the vault lock.

    Regression for the 2026-11-15 incident: the CLI wrapped dispatch in the
    vault lock, so a silent child made the dispatcher own `.lock` for the
    whole window and every other brain command — including the worker it
    just launched — failed with `busy: could not acquire .lock`.
    """

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("lockscope")
        self.card = board.create_task(title="Do work", workspace=self.slug,
                                      agent="opencode", files="a.py")

    def test_concurrent_mutation_succeeds_while_dispatch_waits_for_first_output(self):
        # A silent child: the dispatch watchdog waits out its whole window.
        argv = [sys.executable, "-c", "import time; time.sleep(10)"]
        result_box = {}
        with mock.patch.object(dispatch, "cli_argv", return_value=argv), \
             mock.patch.dict("os.environ", {"BRAIN_DISPATCH_WINDOW": "4"}):
            def runner():
                result_box["result"] = h.cli.main(
                    ["dispatch", self.card["id"], "--workspace", self.slug])

            holder = threading.Thread(target=runner, daemon=True)
            holder.start()
            try:
                # The auto-session mutation happens before the launch, so once
                # the card's session exists the watchdog is about to wait.
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if [s for s in coordination.list_sessions(workspace=self.slug)
                            if str(s["fm"].get("task_id")) == self.card["id"]]:
                        break
                    time.sleep(0.05)
                else:
                    self.fail("dispatch never opened its session")

                # Another brain command takes the lock while the watchdog
                # is still waiting for the silent child's first output byte.
                failure = []

                def mutator():
                    try:
                        with lock(timeout=2.0):
                            coordination.post(text="probe", workspace=self.slug)
                    except TimeoutError as exc:
                        failure.append(f"{exc} — lock owner: {lock_status()['owner']}")

                mutator_thread = threading.Thread(target=mutator)
                mutator_thread.start()
                mutator_thread.join(timeout=5)
                self.assertFalse(mutator_thread.is_alive())
                self.assertEqual([], failure,
                                 "a concurrent brain mutation was blocked by the "
                                 "dispatch watchdog holding the vault lock")
            finally:
                holder.join(timeout=15)
                # Exit 0 on a clean launch, 1 when the watchdog terminated the
                # silent child — both are correct dispatch outcomes.
                self.assertIn(result_box.get("result"), (0, 1), result_box)


class Heartbeat(unittest.TestCase):
    def test_first_run_stops_and_leaves_a_heartbeat(self):
        h.reset_vault()
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            code = daemon.run(interval=5, workspace=h.fresh_workspace("hb"), once=True)
        self.assertEqual(code, 0)
        self.assertTrue(daemon.read_heartbeat().get("stopped"))


if __name__ == "__main__":
    unittest.main()
