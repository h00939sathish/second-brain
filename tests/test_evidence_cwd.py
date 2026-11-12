# -*- coding: utf-8 -*-
"""Card G: run_test must launch on this host, and launch failures must be honest.

Regression guards for two Windows-only lies that were measured 2026-11-05:
  * run_test handed subprocess a registered workspace path that does not exist on
    Windows (WSL paths in the registry) and recorded a fake exit 127 as a signed
    receipt — indistinguishable from a real test failure;
  * knowledge.add stamped `verified_commit` with HEAD at write time, a commit that
    by definition cannot contain the claim being written.
"""

import os
import unittest

import tests.harness as h
from brain import evidence, knowledge, store, vcs, workspaces as ws_mod
from brain.paths import VAULT, usable_cwd


def bogus_wsl_path(slug: str) -> str:
    # What meta/workspaces.json records for workspaces made on the Linux host.
    return f"/mnt/shared/projects/{slug}"


class Launch(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = ws_mod.register(f"bogus-{__import__('uuid').uuid4().hex[:6]}",
                                    path=bogus_wsl_path("second-brain"),
                                    description="registered from the Linux host")
        self.ws_dir = ws_mod.ensure_workspace_dirs(self.slug)

    def test_resolver_falls_back_to_the_vault_for_a_bogus_path(self):
        self.assertFalse(os.path.isdir(bogus_wsl_path("second-brain")))
        path, source = usable_cwd(bogus_wsl_path("second-brain"))
        self.assertEqual(path, str(VAULT))
        self.assertEqual(source, "vault-fallback")
        real = h.fresh_workspace("real")
        path, source = usable_cwd(ws_mod.entry(real)["path"])
        self.assertEqual(source, "registered")

    def test_run_test_executes_when_the_registered_path_is_bogus(self):
        receipt = evidence.run_test(task_id="t-g-launch", command='python -c "print(123)"',
                                    workspace=self.slug)
        self.assertEqual(receipt["exit_code"], 0, receipt["output_snippet"])
        self.assertTrue(receipt.get("ran"), receipt["output_snippet"])
        self.assertIn("123", receipt["output_snippet"])
        self.assertTrue(receipt["transcript_sha256"])
        self.assertGreater(receipt["duration_ms"], 0)
        self.assertEqual(receipt["cwd"], str(VAULT))

    def test_a_real_failure_keeps_its_real_exit_code(self):
        receipt = evidence.run_test(task_id="t-g-fail",
                                    command='python -c "import sys; sys.exit(3)"',
                                    workspace=self.slug)
        self.assertEqual(receipt["exit_code"], 3)
        self.assertTrue(receipt.get("ran"))
        self.assertFalse(receipt["verified"])

    def test_an_unlaunchable_command_is_not_run(self):
        receipt = evidence.run_test(task_id="t-g-nolaunch",
                                    command="definitely-not-a-real-binary-g-xyz",
                                    workspace=self.slug)
        self.assertFalse(receipt.get("ran"))
        self.assertTrue(receipt.get("error"), "a launch failure must say why")
        self.assertEqual(receipt["exit_code"], 127)
        self.assertFalse(receipt["verified"])
        self.assertIn("NOT RUN", evidence.describe_receipt(receipt))

    def test_verify_task_reports_not_run_as_a_launch_failure(self):
        receipt = evidence.run_test(task_id="t-g-verify-nolaunch",
                                    command="definitely-not-a-real-binary-g-xyz",
                                    workspace=self.slug)
        ok, detail = evidence.verify_task("t-g-verify-nolaunch", workspace=self.slug)
        self.assertFalse(ok)
        self.assertNotIn("failed with exit code", detail)
        self.assertIn(receipt["receipt_id"], detail)


class Provenance(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("prov")

    def test_new_claim_is_not_stamped_with_current_head(self):
        result = knowledge.add("a fresh claim", workspace=self.slug)
        record = store.read_record("claims", result["id"], self.slug)
        stamped = record["fm"]["verified_commit"]
        self.assertEqual(stamped, "",
                         "HEAD at write time cannot contain the claim: the stamp would lie")
        self.assertIn("uncommitted", record["body"])
        self.assertIn("uncommitted", record["body"])

    def test_an_explicit_commit_is_stamped_verbatim(self):
        result = knowledge.add("verified elsewhere", workspace=self.slug,
                               verified_commit="abc12345")
        record = store.read_record("claims", result["id"], self.slug)
        self.assertEqual(record["fm"]["verified_commit"], "abc12345")
        self.assertNotIn("uncommitted", record["body"])


if __name__ == "__main__":
    unittest.main()
