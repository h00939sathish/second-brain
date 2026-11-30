import unittest

import tests.harness as h  # noqa: F401
from brain.breaker import BreakerConfig, BreakerInput, CircuitBreaker, UsageSample


class CircuitBreakerTests(unittest.TestCase):
    def test_repeat_loop_escalates_and_holds_until_stale(self):
        cb = CircuitBreaker(BreakerConfig(repeated_tool_limit=3))
        t = 1_000_000
        for i in range(3):
            cb.record_tool_use("codex", "Edit", {"file": "a.py", "line": 1}, now_ms=t + i * 100)
        decisions = cb.tick([BreakerInput(agent_id="codex", progressing=True)], now_ms=t + 500)
        self.assertEqual(decisions[0]["state"]["level"], "steering")
        self.assertEqual(decisions[0]["action"], "steer")
        self.assertEqual(decisions[0]["state"]["cause"], "repeat_loop")

        # Quiet loop holds without recovery within STALE_EVIDENCE_MS (300_000)
        decisions2 = cb.tick([BreakerInput(agent_id="codex", progressing=True)], now_ms=t + 10_000)
        self.assertEqual(decisions2[0]["state"]["level"], "steering")
        self.assertEqual(decisions2[0]["action"], "none")

        # Past stale window, recovers back to healthy
        decisions3 = cb.tick([BreakerInput(agent_id="codex", progressing=True)], now_ms=t + 310_000)
        self.assertEqual(decisions3[0]["state"]["level"], "healthy")

    def test_error_storm_and_hard_stop_ladder(self):
        cb = CircuitBreaker(BreakerConfig(error_storm_limit=2, hard_stop=True))
        t = 2_000_000
        for lvl in ("steering", "constrained", "stopped"):
            cb.record_error("opencode", now_ms=t)
            cb.record_error("opencode", now_ms=t + 10)
            res = cb.tick([BreakerInput(agent_id="opencode", progressing=True)], now_ms=t + 20)
            self.assertEqual(res[0]["state"]["level"], lvl)
            t += 1_000

    def test_floor_cost_cap_blames_only_top_spender(self):
        cb = CircuitBreaker(BreakerConfig(cost_cap_usd=5.0))
        t = 3_000_000
        res = cb.tick([
            BreakerInput(agent_id="cheap", progressing=True,
                         sample=UsageSample("cheap", "s1", t, usd=1.0)),
            BreakerInput(agent_id="heavy", progressing=True,
                         sample=UsageSample("heavy", "s2", t, usd=4.5)),
        ], now_ms=t)
        by_id = {d["state"]["agent_id"]: d for d in res}
        self.assertEqual(by_id["cheap"]["state"]["level"], "healthy")
        self.assertEqual(by_id["heavy"]["state"]["level"], "steering")
        self.assertEqual(by_id["heavy"]["state"]["cause"], "spend")

    def test_velocity_and_debounced_no_progress_respect_compact_grace(self):
        cb = CircuitBreaker(BreakerConfig(token_velocity_per_min=1000))
        t = 4_000_000
        cb.tick([BreakerInput("claude", UsageSample("claude", "s1", t, output_tokens=100), progressing=False)], now_ms=t)
        # During compaction, velocity & no-progress are suppressed
        cb.record_compact_start("claude", now_ms=t + 1_000)
        res_c = cb.tick([BreakerInput("claude", UsageSample("claude", "s1", t + 30_000, output_tokens=5000), progressing=False)], now_ms=t + 30_000)
        self.assertEqual(res_c[0]["state"]["level"], "healthy")
        cb.record_compact_end("claude", now_ms=t + 31_000)
        # After 90s post-compact grace, high velocity trips spend
        t2 = t + 130_000
        res_v = cb.tick([BreakerInput("claude", UsageSample("claude", "s1", t2, output_tokens=100_000), progressing=True)], now_ms=t2)
        self.assertEqual(res_v[0]["state"]["level"], "steering")
        self.assertEqual(res_v[0]["state"]["cause"], "spend")


if __name__ == "__main__":
    unittest.main()
