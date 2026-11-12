# -*- coding: utf-8 -*-
"""Tests for Model Discovery and Selection (brain/models.py and brain models CLI)."""

import io
import unittest
from contextlib import redirect_stdout

import tests.harness as h
from brain import cli, dispatch, models


class TestModels(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("models-test")

    def test_query_live_models_has_required_fields(self):
        for ag in ("agy", "opencode", "claude", "codex", "crush"):
            model_list = models.query_live_models(ag)
            self.assertIsInstance(model_list, list)
            self.assertGreater(len(model_list), 0)
            for m in model_list:
                self.assertIn("id", m)
                self.assertIn("name", m)
                self.assertIn("tier", m)
                self.assertIn(m["tier"], ("reasoning", "balanced", "fast"))

    def test_list_all_models(self):
        all_models = models.list_all_models()
        for expected in ("agy", "opencode", "claude", "codex", "crush", "gemini", "freebuff", "hermes"):
            self.assertIn(expected, all_models)
            self.assertGreater(len(all_models[expected]), 0)

    def test_recommend_model_reasoning_for_planning(self):
        rec = models.recommend_model("codex", prompt="Deep architectural invariants and protocol design", role="planner")
        self.assertEqual("codex", rec["agent"])
        self.assertEqual("reasoning", rec["tier"])
        self.assertIn("-m", rec["flag"])

    def test_recommend_model_balanced_for_builder(self):
        rec = models.recommend_model("agy", prompt="Implement the user authentication endpoint", role="builder")
        self.assertEqual("agy", rec["agent"])
        self.assertEqual("balanced", rec["tier"])
        self.assertIn("--model", rec["flag"])

    def test_recommend_model_fast_for_minor_task(self):
        rec = models.recommend_model("opencode", prompt="fix typo", role="builder")
        self.assertEqual("opencode", rec["agent"])
        self.assertEqual("fast", rec["tier"])
        self.assertIn("-m", rec["flag"])

    def test_format_model_flag(self):
        self.assertEqual(["--model", "gemini-3.1-pro-high"], models.format_model_flag("agy", "gemini-3.1-pro-high"))
        self.assertEqual(["--model", "sonnet"], models.format_model_flag("claude", "sonnet"))
        self.assertEqual(["-m", "o3"], models.format_model_flag("codex", "o3"))
        self.assertEqual(["-m", "opencode/big-pickle"], models.format_model_flag("opencode", "opencode/big-pickle"))
        self.assertEqual([], models.format_model_flag("agy", "default"))
        self.assertEqual([], models.format_model_flag("agy", ""))

    def test_dispatch_cli_argv_includes_model(self):
        argv = dispatch.cli_argv("agy", model="gemini-3.1-pro-high")
        if argv is not None:
            self.assertIn("--model", argv)
            self.assertIn("gemini-3.1-pro-high", argv)

        argv_opencode = dispatch.cli_argv("opencode", model="opencode/big-pickle")
        if argv_opencode is not None:
            self.assertIn("-m", argv_opencode)
            self.assertIn("opencode/big-pickle", argv_opencode)

    def test_cli_models_list(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["models", "list", "--agent", "agy"])
        self.assertEqual(0, code)
        out = buf.getvalue()
        self.assertIn("[AGY]", out)
        self.assertIn("gemini", out)

    def test_cli_models_recommend(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["models", "recommend", "--agent", "agy", "--prompt", "major architectural redesign"])
        self.assertEqual(0, code)
        out = buf.getvalue()
        self.assertIn("RECOMMENDED MODEL FOR AGY", out)
        self.assertIn("reasoning", out)
