# -*- coding: utf-8 -*-
"""Audit remediation B (t-20261105-65faad): the event stream must not lose or duplicate.

Measured by the audit: 20 threads x 10 emits produced 6 unique sequences, lost 4
records, and callers never learned a write failed. These tests pin the fix.
"""

import json
import os
import subprocess
import sys
import threading
import unittest
from unittest import mock

import tests.harness as h
from brain import board, events


def _seqs(slug):
    """Every recorded sequence number for a workspace, file order."""
    return [e["sequence"] for e in events.read_events(workspace=slug, reverse=False, limit=0)]


class TestConcurrentEmit(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("evtconc")

    def test_threads_50x10_500_unique_contiguous_readable(self):
        errors = []

        def worker(i):
            try:
                for j in range(10):
                    events.emit("CONCURRENCY_PROBE", workspace=self.slug,
                                payload={"worker": i, "n": j})
            except Exception as exc:  # surfaced, not hidden from the assertion
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(errors, [])

        seqs = _seqs(self.slug)
        self.assertEqual(500, len(seqs),
                         f"lost or duplicated records: {len(seqs)} readable of 500")
        self.assertEqual(list(range(1, 501)), sorted(seqs),
                         "sequences are not unique and contiguous 1..500")
        self.assertEqual([], events.verify_stream(workspace=self.slug),
                         "verify_stream reports problems on a fresh honest stream")

    def test_processes_50x10_500_unique_contiguous_readable(self):
        env = dict(os.environ, SECOND_BRAIN_VAULT=os.environ["SECOND_BRAIN_VAULT"],
                   EMISSION_WORKSPACE=self.slug)
        procs = [subprocess.Popen(
            [sys.executable, "-c",
             "import os\n"
             "from brain import events\n"
             "ws = os.environ['EMISSION_WORKSPACE']\n"
             "for n in range(10):\n"
             "    events.emit('CONCURRENCY_PROBE', workspace=ws,\n"
             "                payload={'pid': os.getpid(), 'n': n})\n"
             ],
            env=env, cwd=os.getcwd(),
        ) for _ in range(50)]
        for p in procs:
            rc = p.wait(timeout=60)
            self.assertEqual(0, rc, "a child emitter failed")

        seqs = _seqs(self.slug)
        self.assertEqual(500, len(seqs),
                         f"lost or duplicated records: {len(seqs)} readable of 500")
        self.assertEqual(list(range(1, 501)), sorted(seqs),
                         "sequences are not unique and contiguous 1..500")
        self.assertEqual([], events.verify_stream(workspace=self.slug))


class TestEmitFailureIsLoud(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("evtfail")

    def test_append_failure_raises_event_write_error(self):
        with mock.patch.object(events, "_append_line",
                               side_effect=OSError("disk full")):
            with self.assertRaises(events.EventWriteError):
                events.emit("MUST_ABORT", workspace=self.slug)

    def test_board_move_aborts_when_the_audit_event_cannot_be_recorded(self):
        t = board.create_task("audited move", workspace=self.slug)
        with mock.patch.object(events, "_append_line",
                               side_effect=OSError("disk full")):
            with self.assertRaises(events.EventWriteError):
                board.move(t["id"], "planning", workspace=self.slug, agent="codex")


class TestVerifyStream(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("evtverify")

    def _log_path(self):
        edir = events.events_dir(self.slug)
        return next(edir.glob("*.jsonl"))

    def test_clean_stream_verifies_clean(self):
        for _ in range(5):
            events.emit("VERIFY_CLEAN", workspace=self.slug)
        self.assertEqual([], events.verify_stream(workspace=self.slug))

    def test_reports_first_gap(self):
        for _ in range(4):
            events.emit("GAP_PROBE", workspace=self.slug)
        path = self._log_path()
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        path.write_text("".join(l for l in lines if '"sequence": 3' not in l),
                        encoding="utf-8")
        problems = events.verify_stream(workspace=self.slug)
        kinds = [p["kind"] for p in problems]
        self.assertIn("gap", kinds)
        gap = next(p for p in problems if p["kind"] == "gap")
        self.assertEqual(4, gap["sequence"])
        self.assertEqual([3], gap["missing"])

    def test_reports_first_duplicate(self):
        for _ in range(3):
            events.emit("DUP_PROBE", workspace=self.slug)
        path = self._log_path()
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(lines[0])
        problems = events.verify_stream(workspace=self.slug)
        dup = next(p for p in problems if p["kind"] == "duplicate")
        self.assertIn(path.name, dup["file"])

    def test_reports_truncated_trailing_line_without_crashing(self):
        for _ in range(3):
            events.emit("TRUNC_PROBE", workspace=self.slug)
        with open(self._log_path(), "a", encoding="utf-8") as f:
            f.write('{"event_id": "evt_trunc')  # no newline, no close
        problems = events.verify_stream(workspace=self.slug)
        trunc = next(p for p in problems if p["kind"] == "truncated trailing line")
        self.assertIn(self._log_path().name, trunc["file"])
        self.assertTrue(trunc["line"] > 0)

    def test_verify_reports_nothing_for_date_without_events(self):
        """A --date with no file must never come back 'clean': nothing was
        examined, so there is nothing to verify — the auditor must see that."""
        events.emit("DATE_PROBE", workspace=self.slug)
        code, out, err = h.run("events", "--verify", "--date", "1999-01-01",
                               "-w", self.slug)
        self.assertEqual(0, code)
        self.assertIn("nothing to verify", out)
        self.assertNotIn("no gaps", out)

    def test_verify_names_its_scope(self):
        for _ in range(3):
            events.emit("SCOPE_PROBE", workspace=self.slug)
        code, out, err = h.run("events", "--verify", "-w", self.slug)
        self.assertEqual(0, code)
        self.assertIn(self.slug, out)          # workspace stated
        self.assertIn("1 file", out)           # files stated
        self.assertIn("sequences 1-3", out)    # sequence range stated
        self.assertIn("3 records", out)
        self.assertIn("no gaps", out)

    def test_verify_refuses_type_filter_explicitly(self):
        """Audit honours or refuses its filters; --type does not apply to a
        full-stream audit, so it must be refused loudly, never ignored."""
        events.emit("TYPED_PROBE", workspace=self.slug)
        code, out, err = h.run("events", "--verify", "--type", "TYPED_PROBE",
                               "-w", self.slug, expect=1)
        self.assertIn("--type", out + err)
        self.assertNotIn("no gaps", out + err)

    def test_cli_events_verify(self):
        for _ in range(3):
            events.emit("CLR_PROBE", workspace=self.slug)
        import io
        from contextlib import redirect_stdout
        from brain import cli
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["events", "--verify", "--json", "-w", self.slug])
        self.assertEqual(0, code)
        self.assertIn("[]", buf.getvalue())

        with open(self._log_path(), "a", encoding="utf-8") as f:
            f.write('{"trunc')
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["events", "--verify", "-w", self.slug])
        self.assertEqual(0, code)
        self.assertIn("truncated trailing line", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
