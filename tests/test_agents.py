# -*- coding: utf-8 -*-
"""Agent self-configuration is the riskiest code in the project: it edits files the
user did not ask us to own. These tests point it at a throwaway HOME."""

import io
import json
import os
import shutil
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stdout
from pathlib import Path

import tests.harness as h
from brain import agents, cli, const, ecc, paths

REPO_ROOT = Path(__file__).resolve().parents[1]


class ConfigWriters(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="brain-home-"))
        self._original = agents.HOME
        agents.HOME = self.home
        agents.find_cli.cache_clear()  # HOME changed; discovery must re-run
        self.addCleanup(lambda: setattr(agents, "HOME", self._original))
        self.addCleanup(agents.find_cli.cache_clear)

    def write(self, rel, text):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_claude_mcp_is_registered_once_and_is_idempotent(self):
        config = self.write(".claude.json", json.dumps({"numStartups": 7, "mcpServers": {}}))
        actions = []
        agents.configure_claude(actions)
        first = json.loads(config.read_text())
        self.assertEqual(first["numStartups"], 7)          # unrelated keys preserved
        self.assertIn("second-brain", first["mcpServers"])
        self.assertTrue(any("updated" in a for a in actions), actions)

        actions = []
        agents.configure_claude(actions)
        self.assertEqual(json.loads(config.read_text()), first)
        self.assertTrue(any("already configured" in a for a in actions), actions)

    def test_setup_defaults_claude_codex_opencode_and_repo_to_http(self):
        claude = self.write(".claude.json", json.dumps({"mcpServers": {}}))
        codex = self.write(".codex/config.toml", 'model = "gpt"\n')
        opencode = self.write(".config/opencode/opencode.json", json.dumps({
            "mcp": {"stitch": {"type": "local", "command": ["stitch"]}},
        }))
        with unittest.mock.patch.object(agents, "find_cli", return_value="/bin/codex"), \
             unittest.mock.patch.dict(os.environ, {"BRAIN_SESSION_TOKEN": "test-secret-token"}):
            agents.configure_claude([])
            agents.configure_codex([])
            agents.configure_opencode([])

        claude_entry = json.loads(claude.read_text())["mcpServers"]["second-brain"]
        self.assertEqual(claude_entry["type"], "http")
        self.assertEqual(claude_entry["url"], "http://127.0.0.1:8000/mcp")
        self.assertEqual(claude_entry["headers"], {
            "Authorization": "Bearer ${BRAIN_SESSION_TOKEN}"})
        self.assertNotIn("command", claude_entry)

        import tomllib
        codex_entry = tomllib.loads(codex.read_text())["mcp_servers"]["second-brain"]
        self.assertEqual(codex_entry["url"], "http://127.0.0.1:8000/mcp")
        self.assertEqual(codex_entry["bearer_token_env_var"], "BRAIN_SESSION_TOKEN")
        self.assertEqual(codex_entry["startup_timeout_sec"], 10)
        self.assertEqual(codex_entry["tool_timeout_sec"], 30)
        self.assertNotIn("env", codex_entry)

        opencode_data = json.loads(opencode.read_text())
        self.assertEqual(opencode_data["mcp"]["stitch"], {
            "type": "local", "command": ["stitch"]})
        self.assertEqual(opencode_data["mcp"]["second-brain"], {
            "type": "remote", "url": "http://127.0.0.1:8000/mcp",
            "headers": {"Authorization": "Bearer {env:BRAIN_SESSION_TOKEN}"},
            "enabled": True,
        })

        repo = self.home / "repo"
        repo.mkdir()
        repo_manifest = repo / ".mcp.json"
        repo_manifest.write_text(json.dumps({"mcpServers": {"stitch": {"command": "npx"}}}),
                                 encoding="utf-8")
        with unittest.mock.patch.object(paths, "vault_path", return_value=repo):
            agents.configure_repo([])
        repo_data = json.loads(repo_manifest.read_text())
        self.assertEqual(repo_data["mcpServers"]["stitch"], {"command": "npx"})
        repo_entry = repo_data["mcpServers"]["second-brain"]
        self.assertEqual(repo_entry["type"], "http")
        self.assertEqual(repo_entry["url"], "http://127.0.0.1:8000/mcp")
        self.assertEqual(repo_entry["headers"], {
            "Authorization": "Bearer ${BRAIN_SESSION_TOKEN}"})
        rendered_configs = json.dumps({
            "claude": claude_entry, "codex": codex_entry,
            "opencode": opencode_data["mcp"]["second-brain"],
        })
        self.assertNotIn("test-secret-token", rendered_configs)

    def test_stdio_setup_keeps_legacy_entries(self):
        claude = self.write(".claude.json", "{}")
        codex = self.write(".codex/config.toml", 'model = "gpt"\n')
        opencode = self.write(".config/opencode/opencode.json", "{}")
        repo = self.home / "repo"
        repo.mkdir()
        repo_manifest = repo / ".mcp.json"
        repo_manifest.write_text("{}", encoding="utf-8")
        with unittest.mock.patch.object(agents, "find_cli", return_value="/bin/codex"), \
             unittest.mock.patch.object(paths, "vault_path", return_value=repo):
            agents.configure_claude([], stdio=True)
            agents.configure_codex([], stdio=True)
            agents.configure_opencode([], stdio=True)
            agents.configure_repo([], stdio=True)

        entry = json.loads(claude.read_text())["mcpServers"]["second-brain"]
        self.assertIn("command", entry)
        self.assertNotIn("url", entry)
        import tomllib
        codex_entry = tomllib.loads(codex.read_text())["mcp_servers"]["second-brain"]
        self.assertIn("command", codex_entry)
        self.assertIn("env", codex_entry)
        opencode_entry = json.loads(opencode.read_text())["mcp"]["second-brain"]
        self.assertEqual(opencode_entry["type"], "local")
        self.assertIn("command", opencode_entry)
        repo_entry = json.loads(repo_manifest.read_text())["mcpServers"]["second-brain"]
        self.assertIn("command", repo_entry)
        self.assertNotIn("url", repo_entry)

    def test_http_port_comes_from_server_configuration(self):
        from brain import http
        with unittest.mock.patch.object(http, "PORT", 8765):
            self.assertEqual(agents.mcp_http_url(), "http://127.0.0.1:8765/mcp")

    def test_dry_run_reports_both_session_hooks_without_writing(self):
        self.write(".claude.json", "{}")
        self.write(".codex/config.toml", "")
        actions = []
        with unittest.mock.patch.object(agents, "find_cli", return_value="/bin/codex"):
            agents.configure_claude(actions, dry_run=True)
            agents.configure_codex(actions, dry_run=True)
        self.assertFalse((self.home / ".claude" / "settings.json").exists())
        self.assertFalse((self.home / ".codex" / "hooks.json").exists())
        self.assertTrue(any("claude (SessionStart hook): would merge" in a for a in actions),
                        actions)
        self.assertTrue(any("codex (SessionStart hook): would merge" in a for a in actions),
                        actions)

    def test_session_start_hooks_merge_without_replacing_other_hooks(self):
        self.write(".claude.json", "{}")
        existing_claude = {
            "matcher": "",
            "hooks": [{"type": "command", "command": "herdr-agent-state.ps1"}],
        }
        guard = {"matcher": agents.CLAUDE_HOOK_MATCHER,
                 "hooks": [{"type": "command",
                            "command": agents.guard_command("claude")} ]}
        settings = self.write(".claude/settings.json", json.dumps({
            "hooks": {"SessionStart": [existing_claude], "PreToolUse": [guard]},
            "keep": True,
        }))
        codex_existing = {"matcher": "", "hooks": [
            {"type": "command", "command": "herdr-agent-state.ps1"}]}
        codex_hooks = self.write(".codex/hooks.json", json.dumps({"hooks": {
            "SessionStart": [codex_existing], "Interrupt": [{"command": "keep-int"}],
            "Stop": [{"command": "keep-stop"}],
            "UserPromptSubmit": [{"command": "keep-prompt"}],
        }}))

        with unittest.mock.patch.object(agents, "find_cli", return_value="/bin/codex"):
            agents.configure_claude([])
            agents.configure_codex([], stdio=True)
            first_claude = json.loads(settings.read_text())
            first_codex = json.loads(codex_hooks.read_text())
            agents.configure_claude([])
            agents.configure_codex([])

        self.assertEqual(json.loads(settings.read_text()), first_claude)
        self.assertEqual(json.loads(codex_hooks.read_text()), first_codex)
        self.assertEqual(first_claude["hooks"]["SessionStart"][0], existing_claude)
        self.assertEqual(first_claude["hooks"]["PreToolUse"], [guard])
        claude_start = first_claude["hooks"]["SessionStart"]
        self.assertEqual(sum("/api/session/brief" in json.dumps(item)
                             for item in claude_start), 1)
        self.assertIn("herdr-agent-state.ps1", json.dumps(first_codex))
        self.assertEqual(first_codex["hooks"]["Interrupt"], [{"command": "keep-int"}])
        self.assertEqual(first_codex["hooks"]["Stop"], [{"command": "keep-stop"}])
        self.assertEqual(first_codex["hooks"]["UserPromptSubmit"],
                         [{"command": "keep-prompt"}])
        self.assertEqual(sum("/api/session/brief" in json.dumps(item)
                             for item in first_codex["hooks"]["SessionStart"]), 1)

    def test_opencode_plugin_loads_brief_with_fetch_and_keeps_guard(self):
        self.write(".config/opencode/opencode.json", "{}")
        agents.configure_opencode([])
        plugin = self.home / ".config" / "opencode" / "plugin" / "brain-guard.js"
        body = plugin.read_text(encoding="utf-8")
        self.assertIn('fetch("http://127.0.0.1:8000/api/session/brief?format=plain"', body)
        self.assertIn("AbortSignal.timeout(1000)", body)
        self.assertIn('"chat.message"', body)
        self.assertIn('"tool.execute.before"', body)
        brief_loader = body.split("async function loadBrief", 1)[1].split("export default", 1)[0]
        self.assertNotIn("spawnSync", brief_loader)
        self.assertNotIn("execFile", brief_loader)

    def test_claude_hook_is_installed_and_preserves_env(self):
        self.write(".claude.json", "{}")
        settings = self.write(".claude/settings.json",
                              json.dumps({"env": {"ANTHROPIC_BASE_URL": "http://x"},
                                          "theme": "dark"}))
        agents.configure_claude([])
        data = json.loads(settings.read_text())
        self.assertEqual(data["env"]["ANTHROPIC_BASE_URL"], "http://x")
        self.assertEqual(data["theme"], "dark")
        command = data["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        # A missing shim must not block every tool call (the conditional form:
        # the shell/`if exist` variant, whichever the host runs).
        self.assertIn("guard --agent claude", command)
        self.assertTrue(command.startswith('if exist "') if os.name == "nt"
                        else command.startswith("if [ -x "))

    def test_codex_section_replacement_leaves_no_duplicate_table(self):
        self.write(".codex/config.toml", 'model = "gpt"\n'
                                        "\n[mcp_servers.other]\ncommand = \"x\"\n"
                                        "\n[mcp_servers.second-brain]\n"
                                        'command = "/old/python"\n'
                                        "\n[mcp_servers.second-brain.env]\n"
                                        'SECOND_BRAIN_VAULT = "/old/path"\n')
        with unittest.mock.patch.object(agents, "find_cli", return_value="/bin/codex"):
            agents.configure_codex([], stdio=True)
        config = (self.home / ".codex" / "config.toml").read_text()
        self.assertIn("[mcp_servers.other]", config)                 # untouched neighbour
        self.assertEqual(config.count("[mcp_servers.second-brain]"), 1)
        self.assertEqual(config.count("[mcp_servers.second-brain.env]"), 1)
        self.assertNotIn("/old/path", config)
        import tomllib
        # The writer quotes paths through json.dumps, so a Windows path appears
        # backslash-escaped in the text; the parsed value is the contract.
        parsed = tomllib.loads(config)
        self.assertEqual(str(h.VAULT), parsed["mcp_servers"]["second-brain"]["cwd"])
        self.assertEqual(str(h.VAULT),
                         parsed["mcp_servers"]["second-brain"]["env"]["SECOND_BRAIN_VAULT"])
        self.assertEqual(list(parsed["mcp_servers"]), ["other", "second-brain"])

    def test_codex_preflight_refuses_a_broken_block_and_leaves_the_file_untouched(self):
        """The incident of 2026-11-05: brain setup wrote unescaped Windows paths into
        codex config.toml, reported success, and the file bricked the Codex CLI. The
        writer must validate what it is about to write with tomllib and refuse loudly,
        leaving the existing file byte-identical."""
        config = self.write(".codex/config.toml", 'model = "gpt"\n')
        original = config.read_bytes()
        broken = unittest.mock.patch.object(
            agents.json, "dumps", return_value='"D:\\projects"')  # unescaped, invalid TOML
        with broken, unittest.mock.patch.object(agents, "find_cli",
                                                return_value="/bin/codex"):
            with self.assertRaises(ValueError):
                agents.configure_codex([], stdio=True)
        self.assertEqual(config.read_bytes(), original)

    def test_codex_writer_roundtrips_hostile_windows_paths(self):
        """Space, trailing backslash, embedded quote and non-ASCII: whatever the vault
        path is, the written TOML must parse back to the exact same values."""
        import tomllib
        cases = [r"C:\Users\a b", "C:\\", r'C:\Users\quo"te', r"D:\Vaults\ünïcode-путь"]
        for case in cases:
            with self.subTest(case=case):
                with unittest.mock.patch.object(paths, "vault_path", return_value=Path(case)), \
                     unittest.mock.patch.object(agents, "find_cli",
                                                return_value="/bin/codex"):
                    agents.configure_codex([], stdio=True)
                parsed = tomllib.loads(
                    (self.home / ".codex" / "config.toml").read_text(encoding="utf-8"))
                entry = parsed["mcp_servers"]["second-brain"]
                self.assertEqual(entry["cwd"], case)
                self.assertEqual(entry["env"]["SECOND_BRAIN_VAULT"], case)
                self.assertEqual(entry["args"], [str(Path(case) / "mcp" / "brain_mcp.py")])
                self.assertEqual(entry["command"], agents.mcp_server_entry()["command"])

    def test_opencode_rewrites_stale_instruction_paths(self):
        config = self.write(".config/opencode/opencode.json", json.dumps({
            "instructions": ["/home/someone/Work/second-brain/meta/l0_pointers.md",
                            "instructions/plan-debate.md"],
        }))
        agents.configure_opencode([])
        data = json.loads(config.read_text())
        self.assertIn("instructions/plan-debate.md", data["instructions"])
        self.assertIn(str(h.VAULT / "AGENTS.md"), data["instructions"])
        stale = [p for p in data["instructions"] if "/home/someone/" in p]
        self.assertEqual(stale, [])
        self.assertEqual(len(data["instructions"]), len(set(data["instructions"])))
        self.assertIn("second-brain", data["mcp"])

    def test_qoder_settings_keep_plugins_and_gain_mcp(self):
        config = self.write(".qoder/settings.json", json.dumps({
            "enabledPlugins": {"qoder-context@qoderapp-bundler": True},
        }))
        actions = []
        agents.configure_qoder(actions)
        data = json.loads(config.read_text())
        self.assertTrue(data["enabledPlugins"]["qoder-context@qoderapp-bundler"])
        self.assertEqual(data["mcpServers"]["second-brain"]["command"],
                         agents.mcp_server_entry()["command"])
        self.assertTrue(any("updated" in a for a in actions), actions)

        actions = []
        agents.configure_qoder(actions)
        self.assertTrue(any("already configured" in a for a in actions), actions)

    def test_qoder_is_found_in_its_install_dir(self):
        exe = self.home / ".qoder" / "bin" / "qodercli" / "qodercli.exe"
        exe.parent.mkdir(parents=True)
        exe.write_text("", encoding="utf-8")
        exe.chmod(0o755)
        with unittest.mock.patch.object(agents.shutil, "which", return_value=None):
            self.assertEqual(agents.find_cli("qoder"), str(exe))

    def test_guard_plugin_is_generated_and_refreshable(self):
        self.write(".config/opencode/opencode.json", "{}")
        agents.configure_opencode([])
        plugin = self.home / ".config" / "opencode" / "plugin" / "brain-guard.js"
        self.assertTrue(plugin.is_file())
        body = plugin.read_text()
        self.assertIn("brain", body)
        self.assertIn("guard", body)
        # Session lifecycle commands must be able to run, or the guard deadlocks.
        self.assertIn("CLEARANCE", body)

    def test_broken_json_is_reported_not_clobbered(self):
        """A config we cannot parse must be left exactly as it is and reported."""
        config = self.write(".claude.json", "{ this is not json")
        actions = agents.configure(["claude"])
        self.assertTrue(any("FAILED" in a for a in actions), actions)
        self.assertEqual(config.read_text(), "{ this is not json")

    def test_shim_body_points_at_this_vault(self):
        body = agents.shim_body()
        self.assertIn(str(h.VAULT), body)
        self.assertIn("engine.py", body)

    def test_bootstrap_brief_mentions_the_enforced_rules(self):
        text = agents.bootstrap_brief(agent="opencode", workspace="jarvis")
        for needle in ("brain start", "refuses", "brain claim", "brain recall",
                       "--global", "jarvis"):
            self.assertIn(needle, text)

    def test_bootstrap_brief_distinguishes_interactive_and_detached_work(self):
        text = agents.bootstrap_brief(agent="codex", workspace="second-brain")
        self.assertIn("interactive work", text)
        self.assertIn("detached/background", text)
        self.assertIn("BRAIN_EXECUTION_MODE=detached", text)


class Skill(unittest.TestCase):
    """The skill is the only integration that needs no config file, so it has to be
    valid for clients that validate frontmatter strictly."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="brain-home-"))
        self._original = agents.HOME
        agents.HOME = self.home
        self.addCleanup(lambda: setattr(agents, "HOME", self._original))

    def test_frontmatter_is_strictly_valid(self):
        body = agents.skill_body()
        self.assertTrue(body.startswith("---\n"))
        front, _, rest = body[4:].partition("\n---\n")
        fields = dict(line.split(":", 1) for line in front.splitlines()
                      if ":" in line and not line.startswith(" "))
        self.assertEqual(fields["name"].strip(), "second-brain")
        # Clients cap name at 64 chars and require lowercase-with-hyphens.
        self.assertRegex(fields["name"].strip(), r"^[a-z0-9]+(-[a-z0-9]+)*$")
        self.assertLessEqual(len(fields["name"].strip()), 64)
        self.assertLessEqual(len(fields["description"]), 1024)
        self.assertTrue(rest.strip(), "the skill must actually contain instructions")

    def test_installs_into_both_conventions_and_is_idempotent(self):
        actions = []
        agents.install_skill(actions)
        for rel in ((".agents",), (".claude",)):
            target = self.home / rel[0] / "skills" / "second-brain" / "SKILL.md"
            self.assertTrue(target.is_file(), target)
            # The file is written utf-8 (the vault's atomic_write); the skill
            # body carries em-dashes, so a locale-default read would be mojibake.
            self.assertEqual(target.read_text(encoding="utf-8"), agents.skill_body())
        self.assertTrue(agents.skill_installed())

        actions = []
        agents.install_skill(actions)
        self.assertTrue(all("up to date" in a for a in actions), actions)

    def test_project_copy_shadows_the_global_one(self):
        project = self.home / "JARVIS"
        project.mkdir(parents=True)
        actions = []
        agents.install_skill(actions, project_root=str(project))
        for convention in (".agents", ".qoder"):
            self.assertTrue((project / convention / "skills" / "second-brain" / "SKILL.md")
                            .is_file(), convention)
        first = next(a for a in actions if a.startswith("project skill"))
        self.assertIn("JARVIS", first)

    def test_installs_into_qoder_skills_dir(self):
        actions = []
        agents.install_skill(actions)
        target = self.home / ".qoder" / "skills" / "second-brain" / "SKILL.md"
        self.assertTrue(target.is_file(), target)
        self.assertIn(target, agents.skill_targets())

    def test_install_skill_updates_gemini_config_skills_dir(self):
        stale = self.home / ".gemini" / "config" / "skills" / "second-brain" / "SKILL.md"
        stale.parent.mkdir(parents=True)
        stale.write_text("stale v4.1", encoding="utf-8")
        actions = []
        agents.install_skill(actions)
        self.assertEqual(stale.read_text(encoding="utf-8"), agents.skill_body())
        self.assertNotIn("brain_cycle_route", stale.read_text(encoding="utf-8"))

    def test_an_unrelated_skill_file_is_not_touched(self):
        target = self.home / ".agents" / "skills" / "other" / "SKILL.md"
        target.parent.mkdir(parents=True)
        target.write_text("---\nname: other\n---\nkeep me\n", encoding="utf-8")
        agents.install_skill([])
        self.assertEqual(target.read_text(), "---\nname: other\n---\nkeep me\n")

    def test_every_registered_project_is_wired_by_one_setup(self):
        """The point of the skill layer is that adding a project is not a per-agent chore:
        one `brain setup` reaches every directory already in the registry."""
        h.reset_vault()
        from brain import workspaces as ws_mod
        actions = []
        agents.configure_projects(actions, dry_run=True)
        self.assertEqual([a for a in actions if a.startswith("project '")], [],
                         "the fresh vault registers no project paths")

        first, second = h.fresh_workspace("alpha"), h.fresh_workspace("beta")
        actions = []
        agents.configure_projects(actions)
        projects = [a for a in actions if a.startswith("project '")]
        self.assertEqual(len(projects), 2, actions)
        for slug in (first, second):
            root = Path(ws_mod.entry(slug)["path"])
            self.assertTrue((root / ".agents" / "skills" / "second-brain" / "SKILL.md")
                            .is_file(), root)

    def test_the_vault_does_not_get_a_pointer_to_itself(self):
        """The vault's AGENTS.md is the generated brief; a pointer block in it would
        duplicate the whole document into itself."""
        h.reset_vault()
        from brain import workspaces as ws_mod
        ws_mod.register("self", path=str(h.VAULT))
        actions = []
        agents.configure_projects(actions, dry_run=True)
        self.assertEqual([a for a in actions if a.startswith("project '")], [])
        self.assertFalse((h.VAULT / ".agents").exists())

    def test_project_wiring_dry_run_writes_nothing(self):
        h.reset_vault()
        from brain import workspaces as ws_mod
        slug = h.fresh_workspace("dry")
        root = Path(ws_mod.entry(slug)["path"])
        actions = []
        agents.configure_projects(actions, dry_run=True)
        self.assertTrue(any("would write" in a for a in actions), actions)
        self.assertFalse((root / ".agents").exists())

    def test_setup_installs_the_skill_and_the_shim(self):
        h.reset_vault()
        actions = agents.configure([])   # no CLIs in the patched HOME
        self.assertTrue(any(a.startswith("skill:") for a in actions), actions)
        shim_actions = agents.install_shim()
        # The shim is whatever extension the host needs (.cmd on Windows).
        shim = agents.shim_path()
        self.assertTrue(shim.is_file())
        self.assertTrue(os.access(shim, os.X_OK))
        self.assertTrue(any("installed" in a for a in shim_actions), shim_actions)


class DoctorConfigChecks(unittest.TestCase):
    """doctor must PARSE the agent configs (tomllib / json), not grep them, and
    report the parse error or the exact stale field — never a vague 'stale or
    missing entry'."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="brain-home-"))
        self._original = agents.HOME
        agents.HOME = self.home
        self.addCleanup(lambda: setattr(agents, "HOME", self._original))

    def write(self, rel, text):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def checks(self):
        from brain import cli
        return {label: (ok, detail) for label, ok, detail in cli.api_checks()}

    def test_codex_toml_is_parsed_and_the_exact_stale_field_is_reported(self):
        self.write(".codex/config.toml",
                   'model = "gpt"\n'
                   "\n[mcp_servers.second-brain]\n"
                   'command = "/old/python"\n'
                   "\n[mcp_servers.second-brain.env]\n"
                   'SECOND_BRAIN_VAULT = "/old/vault"\n')
        ok, detail = self.checks()["codex MCP config"]
        self.assertFalse(ok)
        self.assertIn("SECOND_BRAIN_VAULT", detail)
        self.assertIn("/old/vault", detail)
        self.assertIn(str(h.VAULT), detail)

    def test_a_toml_parse_error_is_reported_verbatim(self):
        self.write(".codex/config.toml", 'command = "D:\\never-escaped\n')
        ok, detail = self.checks()["codex MCP config"]
        self.assertFalse(ok)
        self.assertIn("parse error", detail)

    def test_claude_json_is_parsed_and_the_exact_stale_field_is_reported(self):
        self.write(".claude.json", json.dumps(
            {"mcpServers": {"second-brain": {"command": "x", "args": ["/old/brain_mcp.py"],
                                             "env": {"SECOND_BRAIN_VAULT": "/old/vault"}}}}))
        ok, detail = self.checks()["claude MCP config"]
        self.assertFalse(ok)
        self.assertIn("SECOND_BRAIN_VAULT", detail)
        self.assertIn("/old/vault", detail)

    def test_a_stale_guard_command_is_reported_with_both_exact_strings(self):
        stale = f"{self.home / '.local' / 'bin' / 'brain.cmd'} guard --agent claude --stdin-json"
        self.write(".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Edit|Write|MultiEdit|NotebookEdit",
             "hooks": [{"type": "command", "command": stale}]},
        ]}}))
        ok, detail = self.checks()["claude guard hook"]
        self.assertFalse(ok)
        self.assertIn(stale, detail)
        self.assertIn(agents.guard_command("claude"), detail)

    def test_a_current_guard_command_passes(self):
        self.write(".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Edit|Write|MultiEdit|NotebookEdit",
             "hooks": [{"type": "command",
                        "command": agents.guard_command("claude")}]},
        ]}}))
        ok, detail = self.checks()["claude guard hook"]
        self.assertTrue(ok, detail)
        self.assertEqual(detail, "ok")

    def test_a_missing_settings_file_names_the_path(self):
        ok, detail = self.checks()["claude guard hook"]
        self.assertFalse(ok)
        self.assertIn("settings.json", detail)

    def test_an_invalid_settings_file_reports_the_parse_error(self):
        self.write(".claude/settings.json", "{not json")
        ok, detail = self.checks()["claude guard hook"]
        self.assertFalse(ok)
        self.assertIn("parse error", detail)

    def test_settings_without_a_pretooluse_guard_is_reported(self):
        self.write(".claude/settings.json", json.dumps({"other": True}))
        self.assertFalse(self.checks()["claude guard hook"][0])
        self.write(".claude/settings.json", json.dumps({"hooks": {"PreToolUse": []}}))
        ok, detail = self.checks()["claude guard hook"]
        self.assertFalse(ok)
        self.assertIn("no PreToolUse guard", detail)

    def test_a_current_codex_and_claude_entry_passes(self):
        entry = agents.mcp_server_entry()
        self.write(".claude.json", json.dumps({"mcpServers": {"second-brain": {
            "command": entry["command"], "args": entry["args"], "env": entry["env"]}}}))
        self.write(".codex/config.toml",
                   "[mcp_servers.second-brain]\n"
                   f'command = {json.dumps(entry["command"])}\n'
                   f"args = [ {json.dumps(entry['args'][0])} ]\n"
                   f"cwd = {json.dumps(str(h.VAULT))}\n"
                   "\n[mcp_servers.second-brain.env]\n"
                   f'SECOND_BRAIN_VAULT = {json.dumps(str(h.VAULT))}\n')
        checks = self.checks()
        for label in ("claude MCP config", "codex MCP config"):
            self.assertTrue(checks[label][0], (label, checks[label][1]))

    def test_streamable_http_claude_codex_and_opencode_entries_pass(self):
        self.write(".claude.json", json.dumps({"mcpServers": {"second-brain": {
            "type": "http", "url": "http://127.0.0.1:8000/mcp",
            "headers": {"Authorization": "Bearer ${BRAIN_SESSION_TOKEN}"},
        }}}))
        self.write(".codex/config.toml",
                   "[mcp_servers.second-brain]\n"
                   'enabled = true\nurl = "http://127.0.0.1:8000/mcp"\n'
                   'bearer_token_env_var = "BRAIN_SESSION_TOKEN"\n'
                   "startup_timeout_sec = 10\ntool_timeout_sec = 30\n")
        self.write(".config/opencode/opencode.json", json.dumps({"mcp": {
            "second-brain": {"type": "remote", "url": "http://127.0.0.1:8000/mcp",
                              "headers": {"Authorization": "Bearer {env:BRAIN_SESSION_TOKEN}"},
                              "enabled": True},
        }}))
        checks = self.checks()
        for label in ("claude MCP config", "codex MCP config", "opencode MCP config"):
            self.assertTrue(checks[label][0], (label, checks[label][1]))


class Shim(unittest.TestCase):
    """The shim is access layer 1: every agent that can run a shell command."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="brain-home-"))
        self._original = agents.HOME
        agents.HOME = self.home
        self.addCleanup(lambda: setattr(agents, "HOME", self._original))

    def test_install_writes_the_shims_the_host_needs(self):
        actions = agents.install_shim()
        bin_dir = self.home / ".local" / "bin"
        if os.name == "nt":
            names = ("brain.cmd", "brain.ps1")
            body = (bin_dir / "brain.ps1").read_text(encoding="utf-8")
            self.assertIn(str(h.VAULT), body)
            self.assertIn("engine.py", body)
            self.assertIn("@args", body)
        else:
            names = ("brain",)
        for name in names:
            self.assertTrue((bin_dir / name).is_file(), name)
        self.assertTrue(any("installed" in a for a in actions), actions)

    def test_when_the_bin_dir_is_off_path_the_note_is_copy_pasteable(self):
        with unittest.mock.patch.dict(os.environ, {"PATH": ""}):
            actions = agents.install_shim()
        note = next(a for a in actions if a.startswith("NOTE:"))
        self.assertIn(str(self.home / ".local" / "bin"), note)
        self.assertIn("SetEnvironmentVariable" if os.name == "nt" else "export PATH", note)

    def test_install_is_idempotent(self):
        agents.install_shim()
        with unittest.mock.patch.dict(os.environ, {"PATH": ""}):
            actions = agents.install_shim()
        self.assertTrue(all("already installed" in a or a.startswith("NOTE:")
                            for a in actions), actions)


class EccRoleBundles(unittest.TestCase):
    """`brain ecc status|import` and the two doctor checks (Phase 3).

    Every case points SECOND_BRAIN_ECC_DIR at a throwaway copy, so an import can
    never rewrite this repository's own `ecc/roles/`.
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="brain-ecc-"))
        self.root = self.tmp / "ecc"
        shutil.copytree(REPO_ROOT / "ecc", self.root)
        patcher = unittest.mock.patch.dict(
            os.environ, {"SECOND_BRAIN_ECC_DIR": str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def run_cli(self, *argv):
        """(exit code, stdout) for one verb, built by the real parser."""
        args = cli.build_parser().parse_args(list(argv))
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli.HANDLERS[args.cmd](args, cli.Out(as_json=True), {})
        return code, buffer.getvalue()

    def bundle(self, role="builder"):
        return (self.root / "roles" / f"{role}.md").read_text(encoding="utf-8")

    def test_status_lists_all_five_roles_with_their_budget(self):
        code, raw = self.run_cli("ecc", "status")
        payload = json.loads(raw)
        self.assertEqual(0, code, raw)
        self.assertEqual([], payload["errors"])
        self.assertEqual(list(const.ROLES), [row["role"] for row in payload["roles"]])
        for row in payload["roles"]:
            self.assertLessEqual(row["chars"], row["max_chars"], row)
            self.assertTrue(row["skills"], row)
            self.assertTrue(row["file"].endswith(f"{row['role']}.md"), row)

    def test_import_merges_a_compact_rule_inside_the_budget(self):
        source = self.tmp / "house-style.md"
        source.write_text("# House style\n\n- Name tests after the invariant.\n",
                          encoding="utf-8")
        before = self.bundle()
        code, raw = self.run_cli("ecc", "import", str(source), "--role", "builder")
        self.assertEqual(0, code, raw)
        after = self.bundle()
        self.assertIn("Name tests after the invariant.", after)
        self.assertIn(before.strip(), after)       # curated, never clobbered
        self.assertLessEqual(len(after), 1600)
        self.assertEqual(str(self.root / "roles" / "builder.md"), json.loads(raw)["file"])

    def test_import_accepts_a_role_alias(self):
        source = self.tmp / "qa.md"
        source.write_text("- Run the suite twice.\n", encoding="utf-8")
        code, raw = self.run_cli("ecc", "import", str(source), "--role", "qa")
        self.assertEqual(0, code, raw)
        self.assertIn("Run the suite twice", self.bundle("tester"))

    def test_import_of_an_unknown_role_writes_nothing(self):
        source = self.tmp / "note.md"
        source.write_text("- never applied\n", encoding="utf-8")
        before = self.bundle()
        code, _ = self.run_cli("ecc", "import", str(source), "--role", "nonsense")
        self.assertNotEqual(0, code)
        self.assertEqual(before, self.bundle())

    def test_import_of_a_missing_file_writes_nothing(self):
        before = self.bundle()
        code, _ = self.run_cli("ecc", "import", str(self.tmp / "absent.md"),
                               "--role", "builder")
        self.assertNotEqual(0, code)
        self.assertEqual(before, self.bundle())

    def test_an_import_over_the_budget_is_refused_intact(self):
        source = self.tmp / "huge.md"
        source.write_text("x" * 1700, encoding="utf-8")
        before = self.bundle()
        code, _ = self.run_cli("ecc", "import", str(source), "--role", "builder")
        self.assertNotEqual(0, code)
        self.assertEqual(before, self.bundle())

    def doctor_checks(self):
        args = cli.build_parser().parse_args(["doctor"])
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli.cmd_doctor(args, cli.Out(as_json=True), {})
        payload = json.loads(buffer.getvalue())
        return code, {item["check"]: item for item in payload["checks"]}

    def test_doctor_reports_valid_ecc_bundles_and_no_retired_models(self):
        h.reset_vault()
        code, checks = self.doctor_checks()
        self.assertTrue(checks["ECC role bundles"]["ok"], checks["ECC role bundles"])
        self.assertIn(f"{len(const.ROLES)} roles validated",
                      checks["ECC role bundles"]["detail"])
        self.assertTrue(checks["no stale hardcoded dead models"]["ok"],
                        checks["no stale hardcoded dead models"])

    def test_doctor_fails_on_an_invalid_ecc_tree(self):
        h.reset_vault()
        empty = self.tmp / "empty-ecc"
        empty.mkdir()
        with unittest.mock.patch.dict(os.environ, {"SECOND_BRAIN_ECC_DIR": str(empty)}):
            code, checks = self.doctor_checks()
        self.assertFalse(checks["ECC role bundles"]["ok"])
        self.assertIn("manifest.json", checks["ECC role bundles"]["detail"])
        self.assertEqual(1, code)

    def test_setup_reports_the_ecc_state(self):
        args = cli.build_parser().parse_args(["setup", "--dry-run", "--no-shim",
                                              "--no-projects"])
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            cli.cmd_setup(args, cli.Out(as_json=True), {})
        actions = json.loads(buffer.getvalue())["actions"]
        self.assertTrue(any(a.startswith(f"ecc: {len(const.ROLES)} role bundle(s) valid")
                            for a in actions), actions)


if __name__ == "__main__":
    unittest.main()
