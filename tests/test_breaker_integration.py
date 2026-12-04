import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import tests.harness as h
from brain import board, breaker, cli, coordination, daemon, dispatch, http


class BreakerIntegrationTests(unittest.TestCase):
    def setUp(self):
        h.reset_vault()

    def test_guard_records_repeated_tool_use_and_blocks_when_stopped(self):
        cfg = h.store.config()
        cfg["breaker"] = {
            "enabled": True,
            "hard_stop": True,
            "repeated_tool_limit": 2,
            "error_storm_limit": 5,
            "token_velocity_per_min": 60000,
            "cost_cap_usd": None,
            "agent_token_caps": {},
        }
        h.store.save_config(cfg)

        cb = breaker.load_breaker("global", cfg)
        for lvl in range(3):
            cb.record_tool_use("codex", "Edit", {"file": "a.py"})
            cb.record_tool_use("codex", "Edit", {"file": "a.py"})
            cb.tick([breaker.BreakerInput("codex", progressing=True)], now_ms=1_000_000 + lvl * 1000)
        breaker.save_breaker("global", cb)

        code, out, _err = h.run("breaker", "--workspace", "global", "--json")
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["agents"]["codex"]["level"], "stopped")

        code2, _out2, err2 = h.run("guard", "--files", "a.py", "--agent", "codex",
                                   "--workspace", "global", expect=None)
        self.assertNotEqual(code2, 0)
        self.assertIn("circuit breaker", err2.lower())

        code3, _out3, _err3 = h.run("breaker", "reset", "--agent", "codex", "--workspace", "global")
        self.assertEqual(code3, 0)
        cb2 = breaker.load_breaker("global", cfg)
        self.assertEqual(cb2.level_for("codex"), "healthy")

    def test_daemon_tick_live_runs_posts_steer_note_on_no_progress(self):
        cfg = h.store.config()
        cfg["breaker"] = {"enabled": True, "hard_stop": False}
        h.store.save_config(cfg)

        task = board.create_task("Stuck task", workspace="global", agent="codex")
        log_file = dispatch.run_dir("global") / f"{task['id']}.log"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text("started\n", encoding="utf-8")
        dispatch.write_run_record("global", task["id"], {
            "task_id": task["id"], "workspace": "global", "agent": "codex",
            "mode": "background", "pid": 99999, "returncode": None, "log": str(log_file),
        })

        stale_now_ms = int((log_file.stat().st_mtime + 120) * 1000)
        with mock.patch.object(daemon, "pid_alive", return_value=True):
            d1 = daemon.tick_live_runs(workspace="global", cfg=cfg, now_ms=stale_now_ms)
            self.assertEqual(d1[0]["action"], "none")
            d2 = daemon.tick_live_runs(workspace="global", cfg=cfg, now_ms=stale_now_ms + 15_000)
            self.assertEqual(d2[0]["action"], "steer")
            self.assertEqual(d2[0]["state"]["cause"], "no_progress")

        notes = coordination.read_notes(workspace="global", limit=5)
        self.assertTrue(any("circuit breaker" in n.get("body", "") for n in notes))

    def test_http_and_mcp_breaker_surfaces(self):
        cfg = h.store.config()
        cb = breaker.load_breaker("global", cfg)
        cb.record_error("opencode")
        cb.tick([breaker.BreakerInput("opencode", progressing=True)], now_ms=1_000_000)
        breaker.save_breaker("global", cb)

        code, out, _err = h.run("breaker", "record-sample", "--agent", "opencode",
                                "--input", "10", "--output", "20", "--usd", "0.01",
                                "--workspace", "global", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["recorded"], "sample")

        mcp_dir = str(Path(__file__).resolve().parents[1] / "mcp")
        if mcp_dir not in sys.path:
            sys.path.insert(0, mcp_dir)
        try:
            import brain_mcp
        except ImportError:
            return
        res = brain_mcp.brain_breaker(action="status", workspace="global")
        self.assertIn("workspace: global", res)


if __name__ == "__main__":
    unittest.main()
