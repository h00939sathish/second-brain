# -*- coding: utf-8 -*-
"""Workspaces are how JARVIS work stays out of TITAN work."""

import subprocess
import tempfile
import unittest
from pathlib import Path

import tests.harness as h
from brain import const, workspaces as ws_mod


class Slugs(unittest.TestCase):
    def test_slugify(self):
        self.assertEqual(ws_mod.slugify("Project TITAN"), "project-titan")
        self.assertEqual(ws_mod.slugify("JARVIS"), "jarvis")
        self.assertEqual(ws_mod.slugify("  weird///name  "), "weird-name")
        self.assertEqual(ws_mod.slugify(""), const.GLOBAL_WORKSPACE)

    def test_resolve_alias_by_name_and_alias(self):
        h.reset_vault()
        slug = ws_mod.register("JARVIS Voice", path=str(h.VAULT / "j"),
                              aliases=["jarvis", "voice-assistant"])
        self.assertEqual(ws_mod.resolve_alias("jarvis"), slug)
        self.assertEqual(ws_mod.resolve_alias("JARVIS Voice"), slug)
        self.assertEqual(ws_mod.resolve_alias("voice-assistant"), slug)
        self.assertEqual(ws_mod.resolve_alias("jarvis-voice"), slug)


class Detection(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("detect")

    def test_marker_file_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            nested = Path(tmp) / "a" / "b"
            nested.mkdir(parents=True)
            Path(tmp, const.WORKSPACE_MARKER).write_text(self.slug + "\n")
            self.assertEqual(ws_mod.detect(cwd=nested), self.slug)

    def test_registered_path_prefix(self):
        path = Path(ws_mod.entry(self.slug)["path"])
        nested = path / "src" / "deep"
        nested.mkdir(parents=True, exist_ok=True)
        self.assertEqual(ws_mod.detect(cwd=nested), self.slug)

    def test_cross_host_paths_list_resolves_live_host_path(self):
        live_dir = h.VAULT / "win-repo"
        live_dir.mkdir(parents=True, exist_ok=True)
        reg = ws_mod.load_registry(reload=True)
        reg["workspaces"]["xhost"] = {
            "name": "CrossHost",
            "path": "/mnt/shared/projects/nonexistent-on-windows",
            "paths": [
                "/mnt/shared/projects/nonexistent-on-windows",
                str(live_dir),
            ],
        }
        ws_mod.save_registry(reg)
        self.assertEqual(ws_mod.registered_path_problem("xhost"), "")
        self.assertEqual(ws_mod.active_path("xhost"), str(live_dir))
        self.assertEqual(ws_mod.detect(cwd=live_dir), "xhost")

    def test_unbound_directory_falls_back_to_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ws_mod.detect(cwd=tmp), ws_mod.default_workspace())

    def test_explicit_beats_everything(self):
        self.assertEqual(ws_mod.detect(cwd="/tmp", explicit=self.slug), self.slug)

    def test_env_var(self):
        self.assertEqual(ws_mod.detect(cwd="/tmp", explicit=""), ws_mod.default_workspace())


class Scoping(unittest.TestCase):
    def test_read_scope_includes_global(self):
        self.assertEqual(ws_mod.read_scope("jarvis"), ["jarvis", const.GLOBAL_WORKSPACE])
        self.assertEqual(ws_mod.read_scope(const.GLOBAL_WORKSPACE), [const.GLOBAL_WORKSPACE])

    def test_write_scope_promotes_to_global(self):
        self.assertEqual(ws_mod.write_scope("jarvis", "global"), const.GLOBAL_WORKSPACE)
        self.assertEqual(ws_mod.write_scope("jarvis"), "jarvis")

    def test_bind_directory_writes_marker(self):
        h.reset_vault()
        slug = h.fresh_workspace("bind")
        with tempfile.TemporaryDirectory() as tmp:
            actions = ws_mod.bind_directory(slug, tmp)
            marker = Path(tmp) / const.WORKSPACE_MARKER
            self.assertTrue(marker.is_file())
            self.assertEqual(marker.read_text().strip(), slug)
            self.assertTrue(any("marker" in a for a in actions))


class BindGitConfig(unittest.TestCase):
    """bind_directory must only write git config when the target IS a repo root.

    Every fixture here lives inside an explicit `git init` repo: Windows temp dirs
    sit under the home directory, which is itself a git repo, so git writes on a
    bare temp path would poison the home repo's config.
    """

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("gitbind")

    def _repo(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        subprocess.run(["git", "init", str(root)], capture_output=True, timeout=30, check=True)
        return root

    def _git_get(self, cwd):
        return subprocess.run(["git", "config", "--get", "brain.workspace"],
                              cwd=str(cwd), capture_output=True, text=True, timeout=30)

    def test_subdirectory_does_not_write_ancestor_repo(self):
        root = self._repo()
        child = root / "child"
        child.mkdir()
        actions = ws_mod.bind_directory(self.slug, str(child), set_git_config=True)
        self.assertNotEqual(self._git_get(root).returncode, 0)
        self.assertTrue(any("skipped" in a for a in actions), actions)
        self.assertEqual((child / const.WORKSPACE_MARKER).read_text().strip(), self.slug)

    def test_repo_root_gets_git_config(self):
        root = self._repo()
        actions = ws_mod.bind_directory(self.slug, str(root), set_git_config=True)
        proc = self._git_get(root)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.strip(), self.slug)
        self.assertTrue(any("git config" in a and "skipped" not in a for a in actions), actions)

    def test_sibling_directory_not_poisoned(self):
        root = self._repo()
        child = root / "child"
        child.mkdir()
        ws_mod.bind_directory(self.slug, str(child), set_git_config=True)
        sibling = root / "sibling"
        sibling.mkdir()
        self.assertEqual(ws_mod.detect(cwd=sibling), ws_mod.default_workspace())


if __name__ == "__main__":
    unittest.main()
