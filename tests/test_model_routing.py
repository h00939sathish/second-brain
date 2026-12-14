# -*- coding: utf-8 -*-
"""Phase 1 of spec-20261214-68fa3f: dynamic model + reasoning-effort routing.

The old shape froze one model id per seat (the opencode default went dead
silently) and every dispatch spent the same reasoning budget whatever the card
was. Here: no id in the table, a TTL-cached live catalogue, and an effort that
follows the shape of the work.

Every catalogue answer is injected through `models._MODEL_CACHE` or a patched
probe, so these tests never depend on which CLIs this host happens to have.
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import tests.harness as h
from brain import agents, board, const, dispatch, models, store

LIVE = {
    "opencode": [
        {"id": "opencode/live-reasoning", "name": "Live Reasoning", "tier": "reasoning"},
        {"id": "opencode/live-balanced", "name": "Live Balanced", "tier": "balanced"},
        {"id": "opencode/live-fast", "name": "Live Fast", "tier": "fast"},
    ],
}


def _seed(agent, rows, live=True):
    models._MODEL_CACHE[agent] = {"models": list(rows), "live": live, "at": time.monotonic()}


class ConstTables(unittest.TestCase):
    def test_no_dead_hardcoded_model_strings(self):
        self.assertNotIn("glm-5.3-flash-free", json.dumps(const.AGENT_CLIS))
        self.assertEqual("", const.AGENT_CLIS["opencode"]["model"],
                         "the slot stays empty so dispatch resolves it live")

    def test_efforts_and_sensitive_paths(self):
        self.assertEqual(("low", "medium", "high", "xhigh"), const.REASONING_EFFORTS)
        self.assertIn("brain/service.py", const.SECURITY_SENSITIVE_PATHS)
        self.assertIn("brain/grants.py", const.SECURITY_SENSITIVE_PATHS)
        self.assertIn("tools/brain-witness.py", const.SECURITY_SENSITIVE_PATHS)

    def test_opencode_fallback_carries_current_ids(self):
        ids = [m["id"] for m in models.FALLBACK_MODELS["opencode"]]
        self.assertIn("opencode/deepseek-v4.1-flash-free", ids)
        self.assertIn("opencode/mimo-v2.6-flash-free", ids)
        self.assertNotIn("opencode/glm-5.3-flash-free", ids)


class ClassifyEffort(unittest.TestCase):
    def test_explicit_frontmatter_wins(self):
        for level in const.REASONING_EFFORTS:
            self.assertEqual(level, models.classify_task_effort({"effort": level, "files": ["a.py"]}))
        # Case and padding are normalised; garbage falls through to the classifier.
        self.assertEqual("low", models.classify_task_effort({"effort": " LOW ", "files": ["a.py"]}))
        self.assertEqual("medium", models.classify_task_effort({"effort": "sometimes", "files": ["a.py", "b.py"]}))

    def test_single_doc_test_or_config_is_low(self):
        for one in ("BRIEF.md", "docs/spec.txt", "meta/config.json", "pyproject.toml",
                    "meta/topology.yaml", "tests/test_x.py"):
            self.assertEqual("low", models.classify_task_effort({"files": [one]}), one)

    def test_standard_two_file_implementation_is_medium(self):
        self.assertEqual("medium", models.classify_task_effort({"files": ["brain/a.py", "brain/b.py"]}))
        self.assertEqual("medium", models.classify_task_effort({"files": "brain/a.py,brain/b.py"}))
        self.assertEqual("medium", models.classify_task_effort(None))

    def test_security_path_is_high_and_xhigh_for_the_orchestrator(self):
        fm = {"files": ["brain/grants.py"]}
        self.assertEqual("high", models.classify_task_effort(fm, role="builder"))
        self.assertEqual("xhigh", models.classify_task_effort(fm, role="orchestrator"))

    def test_wide_or_tagged_card_is_high(self):
        self.assertEqual("high", models.classify_task_effort(
            {"files": ["a.py", "b.py", "c.py", "d.py"]}))
        self.assertEqual("high", models.classify_task_effort(
            {"files": ["a.py"], "tags": ["security"]}))
        self.assertEqual("high", models.classify_task_effort(
            {"files": ["a.py"], "phase": "concurrency hardening"}))


class EffortFlags(unittest.TestCase):
    def test_codex_carries_the_effort(self):
        self.assertEqual(["-c", 'model_reasoning_effort="high"'],
                         models.format_effort_flag("codex", "high"))

    def test_seats_without_the_knob_get_nothing(self):
        for seat in ("opencode", "agy", "claude", "gemini", "crush"):
            self.assertEqual([], models.format_effort_flag(seat, "xhigh"), seat)

    def test_invalid_effort_is_ignored(self):
        self.assertEqual([], models.format_effort_flag("codex", "turbo"))


class LiveModelCache(unittest.TestCase):
    """The probe runs once per TTL, never once per dispatch."""

    def setUp(self):
        models._MODEL_CACHE.clear()
        self.addCleanup(models._MODEL_CACHE.clear)
        self.stdout = "opencode/live-reasoning\nopencode/live-balanced\nopencode/live-fast\n"

    def _patches(self):
        return (mock.patch.object(models.shutil, "which", return_value="/usr/bin/opencode"),
                mock.patch.object(models.subprocess, "run",
                                  return_value=SimpleNamespace(stdout=self.stdout)))

    def test_repeat_calls_share_one_probe_until_the_cache_is_cleared(self):
        which, run = self._patches()
        with which as _w, run as probe:
            first = models.query_live_models("opencode")
            second = models.query_live_models("opencode")
            self.assertEqual(1, probe.call_count, "the second call re-probed the CLI")
            self.assertEqual(["opencode/live-reasoning", "opencode/live-balanced",
                              "opencode/live-fast"], [m["id"] for m in first])
            self.assertEqual(first, second)
            models._MODEL_CACHE.clear()
            models.query_live_models("opencode")
            self.assertEqual(2, probe.call_count, "clearing the cache must force a fresh probe")

    def test_entry_expires_after_the_ttl(self):
        self.assertEqual(300.0, models.MODEL_CACHE_TTL_SECONDS)
        which, run = self._patches()
        with which as _w, run as probe:
            models.query_live_models("opencode")
            models._MODEL_CACHE["opencode"]["at"] -= models.MODEL_CACHE_TTL_SECONDS + 1
            models.query_live_models("opencode")
            self.assertEqual(2, probe.call_count)

    def test_cached_rows_are_a_copy(self):
        which, run = self._patches()
        with which as _w, run:
            models.query_live_models("opencode").clear()
            self.assertTrue(models.query_live_models("opencode"),
                            "a caller mutated the shared cache")

    def test_live_models_is_empty_when_only_the_hint_answered(self):
        with mock.patch.object(models.shutil, "which", return_value=None):
            models.query_live_models("codex")
            self.assertEqual([], models.live_models("codex"))
            self.assertTrue(models.query_live_models("codex"), "the static hint still lists rows")


class DispatchProfile(unittest.TestCase):
    def setUp(self):
        models._MODEL_CACHE.clear()
        self.addCleanup(models._MODEL_CACHE.clear)

    def test_explicit_model_and_effort_win(self):
        _seed("opencode", LIVE["opencode"])
        profile = models.resolve_dispatch_profile(
            "opencode", role="builder", task_fm={"files": ["brain/grants.py"], "model": "opencode/task"},
            explicit_model="opencode/flag", explicit_effort="low")
        self.assertEqual({"agent": "opencode", "model": "opencode/flag",
                          "effort": "low", "source": "explicit"}, profile)

    def test_task_frontmatter_beats_the_catalogue(self):
        _seed("opencode", LIVE["opencode"])
        profile = models.resolve_dispatch_profile(
            "opencode", task_fm={"model": "opencode/task", "files": ["a.py", "b.py"]})
        self.assertEqual("opencode/task", profile["model"])
        self.assertEqual("task", profile["source"])
        self.assertEqual("medium", profile["effort"])

    def test_live_catalogue_supplies_the_model_and_the_effort_tier(self):
        _seed("opencode", LIVE["opencode"])
        self.assertEqual("opencode/live-fast",
                         models.resolve_dispatch_profile("opencode", task_fm={"files": ["README.md"]})["model"])
        self.assertEqual("opencode/live-balanced",
                         models.resolve_dispatch_profile("opencode", task_fm={"files": ["a.py", "b.py"]})["model"])
        profile = models.resolve_dispatch_profile("opencode", task_fm={"files": ["brain/grants.py"]})
        self.assertEqual(("opencode/live-reasoning", "live", "high"),
                         (profile["model"], profile["source"], profile["effort"]))

    def test_opencode_falls_back_to_its_hint_when_offline(self):
        with mock.patch.object(models.shutil, "which", return_value=None):
            profile = models.resolve_dispatch_profile("opencode", task_fm={"files": ["a.py", "b.py"]})
        self.assertEqual("fallback", profile["source"])
        self.assertTrue(profile["model"].startswith("opencode/"), profile)

    def test_seats_without_a_live_api_keep_their_own_default(self):
        with mock.patch.object(models.shutil, "which", return_value=None):
            for seat in ("codex", "claude"):
                profile = models.resolve_dispatch_profile(seat, role="builder",
                                                          task_fm={"files": ["a.py"]})
                self.assertEqual({"agent": seat, "model": "", "effort": "medium",
                                  "source": "harness-default"}, profile, seat)


class ArgvPropagation(unittest.TestCase):
    def setUp(self):
        models._MODEL_CACHE.clear()
        self.addCleanup(models._MODEL_CACHE.clear)
        patcher = mock.patch.object(agents, "find_cli", return_value=str(sys.executable))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_codex_carries_effort_alongside_exec_dash(self):
        argv = dispatch.cli_argv("codex", task_fm={"files": ["brain/http.py"]})
        self.assertIn("exec", argv)
        self.assertIn("-", argv)
        self.assertIn("-c", argv)
        self.assertIn('model_reasoning_effort="high"', argv)
        self.assertNotIn("-m", argv, "codex has no live catalogue here, so no model flag")

    def test_opencode_keeps_one_model_flag_and_no_effort_flag(self):
        _seed("opencode", LIVE["opencode"])
        argv = dispatch.cli_argv("opencode", task_fm={"files": ["brain/a.py", "brain/b.py"]})
        self.assertEqual(1, argv.count("-m"))
        self.assertIn("opencode/live-balanced", argv)
        self.assertNotIn("-c", argv)

    def test_explicit_argv_arguments_are_forwarded(self):
        argv = dispatch.cli_argv("codex", model="gpt-5.6-terra", effort="xhigh")
        self.assertIn("gpt-5.6-terra", argv)
        self.assertIn('model_reasoning_effort="xhigh"', argv)


class DispatchRunRecord(unittest.TestCase):
    """The profile reaches run.json, not just the argv."""

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("routing")
        self.addCleanup(models._MODEL_CACHE.clear)
        _seed("opencode", LIVE["opencode"])
        patcher = mock.patch.object(
            dispatch, "cli_argv",
            return_value=[sys.executable, "-c", "import sys; sys.stdin.read()"])
        patcher.start()
        self.addCleanup(patcher.stop)

    def _card(self, files):
        return board.create_task(title="Route me", workspace=self.slug,
                                 agent="opencode", files=files)

    def test_resolved_model_and_effort_land_in_the_run_record(self):
        card = self._card("brain/grants.py")
        result = dispatch.dispatch(card["id"], workspace=self.slug, wait=True)
        self.assertTrue(result["ok"], result)
        run = dispatch.read_run_record(self.slug, card["id"])
        self.assertEqual("opencode/live-reasoning", run["model"])
        self.assertEqual("high", run["effort"])

    def test_explicit_request_overrides_the_profile(self):
        card = self._card("README.md")
        result = dispatch.dispatch(card["id"], workspace=self.slug, wait=True,
                                   model="opencode/big-pickle", effort="xhigh")
        self.assertTrue(result["ok"], result)
        run = dispatch.read_run_record(self.slug, card["id"])
        self.assertEqual(("opencode/big-pickle", "xhigh"), (run["model"], run["effort"]))


if __name__ == "__main__":
    unittest.main()
