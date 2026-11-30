import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tests.harness as h  # noqa: F401
from brain import http, paths


class DynamicVaultTests(unittest.TestCase):
    def test_paths_reflect_env_change_after_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"SECOND_BRAIN_VAULT": tmp}):
                expected = Path(tmp).resolve()
                self.assertEqual(paths.vault_path(), expected)
                self.assertEqual(paths.VAULT, expected)
                self.assertEqual(paths.meta_path(), expected / "meta")
                self.assertEqual(paths.workspaces_root(), expected / "workspaces")
                self.assertEqual(http.dist_dir(), expected / "dist")


if __name__ == "__main__":
    unittest.main()
