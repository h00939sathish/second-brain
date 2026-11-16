# -*- coding: utf-8 -*-
"""auto-cycle must never hold the vault lock across the dispatch watchdog.

Regression for t-20261116-0131de: `brain auto-cycle` ran under main()'s whole
handler lock while `daemon.auto_cycle` called `dispatch.dispatch` with the
default `self_lock=False`, so a silent child made the CLI own `.lock` for the
entire first-output window and every concurrent brain command failed with
`busy: could not acquire .lock`. The daemon loop, on the other hand, called
`auto_cycle` with no lock at all, so its board mutations ran unlocked.
"""

import sys
import threading
import time
import unittest
from unittest import mock

import tests.harness as h
from brain import board, coordination, daemon, dispatch
from brain.paths import lock, lock_status


class AutoCycleCliLockScope(unittest.TestCase):
    """The auto-cycle CLI must self-lock, like `dispatch` since t-20261115-db18e1."""

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("autolock")
        self.card = board.create_task(title="Do work", workspace=self.slug,
                                      agent="opencode", files="a.py")

    def test_concurrent_mutation_succeeds_while_auto_cycle_waits_for_first_output(self):
        # A silent child: the dispatch watchdog waits out its whole window.
        argv = [sys.executable, "-c", "import time; time.sleep(10)"]
        result_box = {}
        with mock.patch.object(dispatch, "cli_argv", return_value=argv), \
             mock.patch.dict("os.environ", {"BRAIN_DISPATCH_WINDOW": "4"}):
            def runner():
                result_box["result"] = h.cli.main(
                    ["auto-cycle", "--workspace", self.slug])

            holder = threading.Thread(target=runner, daemon=True)
            holder.start()
            try:
                # The backlog->planning move and the auto-session mutation both
                # happen before the launch, so once the card's session exists
                # the watchdog is about to wait.
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if [s for s in coordination.list_sessions(workspace=self.slug)
                            if str(s["fm"].get("task_id")) == self.card["id"]]:
                        break
                    time.sleep(0.05)
                else:
                    self.fail("auto-cycle never opened its session")

                # Another brain command takes the lock while the watchdog is
                # still waiting for the silent child's first output byte.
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
                                 "a concurrent brain mutation was blocked by "
                                 "auto-cycle holding the vault lock across the "
                                 "dispatch watchdog")
            finally:
                holder.join(timeout=15)
                # Exit 0 on any auto-cycle outcome (stalled dispatch reports
                # through the payload, not the exit code) — the point of this
                # test is the concurrent mutation above.
                self.assertIn(result_box.get("result"), (0, 1), result_box)


class DaemonMutationLocking(unittest.TestCase):
    """The daemon path calls auto_cycle with no outer lock: its own board
    mutations (the backlog->planning move) must take the short vault lock
    themselves, instead of running unlocked next to a held lock."""

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("dlock")
        self.card = board.create_task(title="Do work", workspace=self.slug,
                                      agent="opencode", files="a.py")

    def test_board_move_waits_for_a_held_vault_lock_instead_of_running_unlocked(self):
        holder_ready = threading.Event()
        release = threading.Event()

        def external_mutation():
            with lock(command="external-mutator", timeout=5.0):
                holder_ready.set()
                release.wait(timeout=10)

        thread = threading.Thread(target=external_mutation)
        thread.start()
        self.assertTrue(holder_ready.wait(timeout=5),
                        "external mutation never took the vault lock")
        try:
            observed = {}
            real_move = board.move

            def probing_move(task_id, status, **kwargs):
                observed["owner_command"] = (lock_status()["owner"] or {}).get("command", "")
                return real_move(task_id, status, **kwargs)

            calls = {}

            def fake_dispatch(task_id, **kwargs):
                calls["self_lock"] = kwargs.get("self_lock")
                return {"ok": True, "agent": "opencode"}

            with mock.patch.object(board, "move", probing_move), \
                 mock.patch.object(dispatch, "dispatch", fake_dispatch):
                result = daemon.auto_cycle(workspace=self.slug)
            self.assertTrue(result.get("ok"), result)
            self.assertEqual("dispatch", result.get("action"), result)
            # auto-cycle's own board.move must run under a short lock: it may
            # wait for the held lock and then find its own command as owner,
            # but it must never mutate the board while another command's lock
            # is still held.
            self.assertNotEqual(
                "external-mutator", observed.get("owner_command"),
                "auto-cycle's board.move ran unlocked while another command "
                "held the vault lock")
        finally:
            release.set()
            thread.join(timeout=10)
        self.assertEqual(
            "planning",
            board.get_task(self.card["id"], self.slug)[1]["fm"].get("status"))
        # The dispatch hand-off itself must carry self_lock so its board
        # mutations are covered the same way on the daemon path.
        self.assertIs(True, calls.get("self_lock"))


if __name__ == "__main__":
    unittest.main()
