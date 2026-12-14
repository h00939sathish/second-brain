# -*- coding: utf-8 -*-
"""Dispatch must be platform-neutral, and must never spawn a real agent in tests."""

import json
import pathlib
import shutil
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest import mock

import tests.harness as h
from brain import agents, board, const, coordination, daemon, dispatch, evidence, http, store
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
        self.assertEqual(env["BRAIN_EXECUTION_MODE"], "detached")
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

    def test_prompt_carries_routing_and_an_ecc_pointer_not_the_bundle(self):
        text = dispatch.build_prompt(self.task, workspace=self.slug, agent="opencode",
                                     model="opencode/live-abc", effort="high")
        self.assertIn("brain://session/ecc.md", text)
        self.assertIn("brain ecc status", text)
        self.assertIn("opencode/live-abc", text)
        self.assertIn("effort high", text)
        # A pointer, never the role's whole rule book: the child reads that one
        # resource when it needs it, so every prompt does not carry it.
        self.assertNotIn("Keep the diff surgical", text)

    def test_prompt_derives_effort_and_names_the_harness_default(self):
        text = dispatch.build_prompt(self.task, workspace=self.slug, agent="agy")
        self.assertIn("effort medium", text)      # two files: a standard card
        self.assertIn("harness default", text)    # agy's model slot stays unpinned

    def test_frontmatter_effort_wins_over_the_shape_of_the_work(self):
        task = dict(self.task)
        task["fm"] = dict(task["fm"], effort="low")
        text = dispatch.build_prompt(task, workspace=self.slug, agent="opencode")
        self.assertIn("effort low", text)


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

    def test_dispatch_hands_the_child_its_routing_and_the_ecc_pointer(self):
        result = dispatch.dispatch(self.card["id"], workspace=self.slug, wait=True,
                                   effort="high")
        self.assertTrue(result["ok"], result)
        run = dispatch.read_run_record(self.slug, self.card["id"])
        self.assertEqual("high", run["effort"])
        prompt_text = pathlib.Path(run["prompt"]).read_text(encoding="utf-8")
        self.assertIn("brain://session/ecc.md", prompt_text)
        self.assertIn("effort high", prompt_text)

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


class AgyMcpStaging(unittest.TestCase):
    """spec-20261214-2d4a86 phase 3: agy reads no env vars, so dispatch writes it
    an ephemeral `.agents/mcp_config.json` with the literal bearer token —
    sealed, git-excluded, and deleted when the run ends. A leftover file is a
    leaked credential, so every exit path is covered here."""

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("agymcp")
        self.card = board.create_task(title="Do work", workspace=self.slug, agent="agy",
                                      files="a.py")
        self.cwd = pathlib.Path(dispatch.resolve_cwd(self.slug))
        (self.cwd / ".git" / "info").mkdir(parents=True, exist_ok=True)
        self.cfg = self.cwd / ".agents" / "mcp_config.json"
        self.sealed = []
        real_seal = dispatch.paths.seal_private

        def spy_seal(path):
            self.sealed.append(str(path))
            real_seal(path)

        patcher = mock.patch.object(dispatch.paths, "seal_private", side_effect=spy_seal)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _stub(self, copy_to=None):
        """Stand-in for the agy CLI: it copies the staged config out before
        dispatch deletes it, then consumes the prompt."""
        if copy_to is None:
            return [sys.executable, "-c", "import sys; sys.stdin.read()"]
        return [sys.executable, "-c",
                f"import shutil, sys; shutil.copy({dispatch.AGY_MCP_REL!r}, "
                f"{str(copy_to)!r}); sys.stdin.read()"]

    def _dispatch(self, argv, **kwargs):
        with mock.patch.object(dispatch, "cli_argv", return_value=argv):
            return dispatch.dispatch(self.card["id"], workspace=self.slug, **kwargs)

    def _exclude_lines(self):
        exclude = self.cwd / ".git" / "info" / "exclude"
        return exclude.read_text(encoding="utf-8").splitlines()

    def test_wait_run_stages_a_sealed_excluded_config_then_deletes_it(self):
        copy = pathlib.Path(tempfile.mkdtemp(prefix="agy-mcp-")) / "mcp_config.json"
        self.addCleanup(shutil.rmtree, copy.parent, True)
        result = self._dispatch(self._stub(copy), wait=True)
        self.assertTrue(result["ok"], result)

        entry = json.loads(copy.read_text(encoding="utf-8"))["mcpServers"]["second-brain"]
        self.assertEqual(entry["serverUrl"], f"http://127.0.0.1:{http.PORT}/mcp")
        self.assertRegex(entry["headers"]["Authorization"], r"^Bearer sbg_\S+$")
        self.assertIs(entry["eager"], True)
        self.assertEqual(entry["timeoutSeconds"], 30)

        self.assertEqual(self.sealed, [str(self.cfg)], "the token file was not sealed")
        self.assertFalse(self.cfg.exists(), "the staged token survived a wait run")
        self.assertIn(".agents/mcp_config.json", self._exclude_lines())

        # Idempotent staging: a second dispatch must not duplicate the exclude line.
        self._dispatch(self._stub(), wait=True)
        self.assertEqual(self._exclude_lines().count(".agents/mcp_config.json"), 1)
        self.assertFalse(self.cfg.exists())

    def test_launch_failure_removes_the_staged_config(self):
        missing = self.cwd / "no-such-agy-cli"
        result = self._dispatch([str(missing)], wait=True)
        self.assertFalse(result["ok"], result)
        self.assertIn("failed to start", result["detail"])
        self.assertEqual(self.sealed, [str(self.cfg)], "the config was never staged")
        self.assertFalse(self.cfg.exists(), "a failed launch left the token on disk")

    def test_async_run_records_the_config_and_the_daemon_reaps_it(self):
        result = self._dispatch([sys.executable, "-c", "import sys; sys.stdin.read()"])
        self.assertTrue(result["ok"], result)
        run = dispatch.read_run_record(self.slug, self.card["id"])
        self.assertEqual(run["agy_mcp_config"], str(self.cfg))
        self.assertTrue(self.cfg.exists())

        deadline = time.monotonic() + 30
        while daemon.pid_alive(run["pid"]) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(daemon.pid_alive(run["pid"]), "the stub child never exited")
        daemon.reap_dead_run_grants(self.slug)
        self.assertFalse(self.cfg.exists(), "the daemon left the staged token behind")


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


class PostLaunchRecordLoss(unittest.TestCase):
    """Regression t-20261116-3723eb: a post-launch vault write must never be
    lost because the freshly launched child grabbed the vault lock first.

    The child runs brain commands from its first second and can hold .lock
    for minutes (its own `engine.py test` receipt holds it by design). The
    post-launch record and receipt writes took the full-length lock, so the
    acquire raised TimeoutError *after* a successful launch — no run record,
    no ok:True, and the caller lost the pid/session it had just started
    (live 2026-11-16, twice).

    The lock here is the real `brain.paths.lock` against the real launch
    path — nothing is mocked. Every hold is bounded and every wait has an
    explicit deadline, so the suite cannot hang.
    """

    HOLD = 16.0  # just past the parent's default 15s lock-acquire window

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("postlock")
        self.card = board.create_task(title="Do work", workspace=self.slug,
                                      agent="opencode", files="a.py")
        self.repo = pathlib.Path(dispatch.__file__).resolve().parent.parent
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="dispatch-postlock-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _wait_lock_free(self, seconds=30):
        """Bounded hygiene wait so a still-holding stub can never stall the
        next test's reset_vault (an open .lock handle cannot be unlinked on
        Windows). Never raises."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if not lock_status()["locked"]:
                return True
            time.sleep(0.1)
        return False

    def _holder_thread(self, hold, wait_for=None, on_held=None, timeout=30):
        """A thread that takes the REAL vault lock and holds it past the
        parent's acquire window — the live-incident contention, in-process.
        wait_for: path that must exist before the lock is taken."""
        def run():
            deadline = time.monotonic() + timeout
            while wait_for is not None and not wait_for.exists():
                if time.monotonic() > deadline:
                    return
                time.sleep(0.05)
            try:
                with lock(timeout=60, command="test-holder", workspace=self.slug):
                    if on_held is not None:
                        on_held()
                    time.sleep(hold)
            except TimeoutError:
                pass
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread

    def test_background_record_survives_child_holding_the_lock(self):
        """The launched child itself takes the vault lock before producing
        its first output byte: the post-launch record write must not raise
        and must not be lost."""
        helper = self.tmp / "lock_helper.py"
        helper.write_text(textwrap.dedent("""
            import os, sys, time
            sys.path.insert(0, os.environ["STUB_REPO"])
            from brain.paths import lock
            # Acquire FIRST, then produce output: the parent passing its
            # first-output watchdog is the proof the child owns .lock now.
            with lock(timeout=60, command="stub-child",
                      workspace=os.environ["STUB_WS"]):
                sys.stdout.write("child holds the vault lock\\n")
                sys.stdout.flush()
                time.sleep(float(os.environ["STUB_HOLD"]))
        """).lstrip(), encoding="utf-8")
        try:
            with mock.patch.object(dispatch, "cli_argv",
                                   return_value=[sys.executable, str(helper)]), \
                 mock.patch.dict("os.environ", {
                     "BRAIN_DISPATCH_WINDOW": "8",
                     "STUB_REPO": str(self.repo),
                     "STUB_WS": self.slug,
                     "STUB_HOLD": str(self.HOLD),
                 }):
                result = dispatch.dispatch(self.card["id"], workspace=self.slug,
                                           self_lock=True)
            self.assertTrue(result["ok"], result)
            self.assertTrue(result.get("pid"))
            # The stub child still owns the lock right now, so the record
            # below was written under contention, not after a lucky window.
            self.assertTrue(lock_status()["locked"],
                            "stub child was not holding the lock during the write")
            run = dispatch.read_run_record(self.slug, self.card["id"])
            self.assertEqual(run["session_id"], result["session_id"])
            self.assertEqual(run["agent"], "opencode")
            self.assertEqual(run["mode"], "background")
        finally:
            self._wait_lock_free()

    def test_tab_record_survives_a_holder_that_grabbed_the_lock(self):
        """Tab mode shares the defect: its record write happens after the
        launch and must survive a lock holder too. The session is pre-opened
        so dispatch's tab path contains no pre-launch lock site and the
        holder can own the lock from the start deterministically."""
        coordination.start(agent="opencode", workspace=self.slug, project=self.slug,
                           task="Do work", task_id=self.card["id"], files=["a.py"],
                           force=True, move_card=True)
        holder = self._holder_thread(self.HOLD)
        try:
            # Headless: open_tab must not open a real terminal window; the
            # site under test is the record write that follows the launch.
            with mock.patch.object(dispatch, "TERMINALS", ()):
                result = dispatch.dispatch(self.card["id"], workspace=self.slug,
                                           tab=True, self_lock=True)
            self.assertTrue(result["ok"], result)
            self.assertTrue(lock_status()["locked"],
                            "holder was not holding the lock during the write")
            run = dispatch.read_run_record(self.slug, self.card["id"])
            self.assertEqual(run["session_id"], result["session_id"])
            self.assertEqual(run["mode"], "tab")
        finally:
            self._wait_lock_free()
            holder.join(timeout=30)

    def test_wait_receipt_survives_a_holder_when_the_child_exits(self):
        """Wait mode: the child exits 0 while a third party holds the lock,
        so both the record and the sealed receipt must still be filed."""
        marker = self.tmp / "child-ran.txt"
        ready = self.tmp / "holder-holds.txt"
        helper = self.tmp / "exit_helper.py"
        helper.write_text(textwrap.dedent("""
            import os, pathlib, time
            pathlib.Path(os.environ["STUB_MARKER"]).write_text("ran", encoding="utf-8")
            deadline = time.time() + 30
            while not pathlib.Path(os.environ["STUB_READY"]).exists():
                if time.time() > deadline:
                    break
                time.sleep(0.05)
        """).lstrip(), encoding="utf-8")
        holder = self._holder_thread(self.HOLD, wait_for=marker,
                                     on_held=lambda: ready.write_text("go", encoding="utf-8"))
        try:
            with mock.patch.object(dispatch, "cli_argv",
                                   return_value=[sys.executable, str(helper)]), \
                 mock.patch.dict("os.environ", {
                     "STUB_REPO": str(self.repo),
                     "STUB_MARKER": str(marker),
                     "STUB_READY": str(ready),
                 }):
                result = dispatch.dispatch(self.card["id"], workspace=self.slug,
                                           wait=True, self_lock=True)
            self.assertTrue(marker.exists(), "stub child never ran")
            self.assertTrue(result["ok"], result)
            self.assertTrue(lock_status()["locked"],
                            "holder was not holding the lock during the writes")
            run = dispatch.read_run_record(self.slug, self.card["id"])
            self.assertEqual(run["returncode"], 0)
            self.assertEqual(run["session_id"], result["session_id"])
            receipts = sorted(evidence.receipts_dir(self.slug).glob("rcpt_*.json"))
            self.assertTrue(receipts, "no receipt was filed for the completed run")
            sealed = json.loads(receipts[-1].read_text(encoding="utf-8"))
            self.assertEqual(sealed["task_id"], self.card["id"])
            self.assertEqual(sealed["session_id"], result["session_id"])
            self.assertEqual(sealed["exit_code"], 0)
        finally:
            self._wait_lock_free()
            holder.join(timeout=30)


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
