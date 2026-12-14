# -*- coding: utf-8 -*-
"""Agent discovery and self-configuration.

The goal: bringing a new agent to the brain should require no per-agent hand-editing.
Three layers, cheapest first, so any agent that can run a shell command is reachable:

  1. `brain` on PATH — works for every agent, no config file at all
  2. native MCP registration — written automatically into whatever config file each
     installed agent actually reads (Claude, Codex, opencode, Gemini/Antigravity,
     Qoder, Crush)
  3. `AGENTS.md` + `brain bootstrap` — a paste-in brief for anything else, including
     hosted or closed agents (Freebuff, cloud IDEs) that cannot read local config

Every writer is idempotent, backs the file up first, preserves its mode, and only
touches the keys it owns.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

from . import paths
from . import const, workspaces as ws_mod
from .paths import (USER_CONFIG, atomic_write, now, read_json, read_text, write_json)

import functools
HOME = Path.home()
BACKUP_SUFFIX = ".brainbak"


# ---- discovery -----------------------------------------------------------


@functools.lru_cache(maxsize=64)
def find_cli(agent: str):
    """Absolute path of an agent CLI, or None. Tries PATH, then ~/.local/bin."""
    spec = const.AGENT_CLIS.get(agent)
    if not spec:
        return None
    candidates = list(spec["bins"])
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    for hint in spec.get("paths", ()):
        candidate = Path(hint)
        if not candidate.is_absolute():
            candidate = HOME / candidate
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    for name in candidates:
        for directory in (HOME / ".local" / "bin", HOME / "bin", HOME / ".cargo" / "bin"):
            candidate = directory / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def installed(agent: str) -> bool:
    return find_cli(agent) is not None


def detect_agents() -> dict:
    return {name: find_cli(name) for name in const.AGENT_CLIS}


def python_for_mcp() -> str:
    """Prefer the MCP venv interpreter (it has the `mcp` package), else python3."""
    venv = paths.vault_path() / "mcp" / ".venv"
    for candidate in (venv / "bin" / "python", venv / "Scripts" / "python.exe"):
        if candidate.exists():
            return str(candidate)
    return shutil.which("python3") or shutil.which("python") or "python3"


def mcp_server_entry() -> dict:
    return {
        "command": python_for_mcp(),
        "args": [str(paths.vault_path() / "mcp" / "brain_mcp.py")],
        "env": {"SECOND_BRAIN_VAULT": str(paths.vault_path())},
        "description": "Second Brain — shared memory, task board and agent coordination.",
    }


def mcp_http_url() -> str:
    """Loopback Streamable HTTP endpoint used by the modern agent clients."""
    # brain.http.PORT is derived from the same environment variable. Avoid importing
    # the HTTP server here: `brain setup` should not load the server's full dependency
    # tree just to render a URL.
    server_module = sys.modules.get(f"{__package__}.http")
    port = int(getattr(server_module, "PORT", os.environ.get("PORT", "8000")))
    return f"http://127.0.0.1:{port}/mcp"


def mcp_http_entry(agent: str = "claude") -> dict:
    """Token-safe HTTP entry for the three harnesses with native remote MCP support."""
    url = mcp_http_url()
    if agent == "codex":
        return {"url": url, "bearer_token_env_var": "BRAIN_SESSION_TOKEN"}
    if agent == "opencode":
        return {"type": "remote", "url": url,
                "headers": {"Authorization": "Bearer {env:BRAIN_SESSION_TOKEN}"},
                "enabled": True}
    return {"type": "http", "url": url,
            "headers": {"Authorization": "Bearer ${BRAIN_SESSION_TOKEN}"}}


# ---- file helpers --------------------------------------------------------


def _backup(path: Path) -> str:
    if not path.exists():
        return ""
    target = path.with_name(path.name + f"{BACKUP_SUFFIX}-{now().replace(':', '')}")
    shutil.copy2(path, target)
    return str(target)


def _write_preserving_mode(path: Path, text: str) -> None:
    mode = None
    if path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
    atomic_write(path, text)
    if mode is not None:
        os.chmod(path, mode)


def _load_json(path: Path) -> dict:
    data = read_json(path, None)
    if data is None:
        if path.exists():
            raise ValueError(f"{path} exists but is not valid JSON; fix it or move it aside")
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    return data


def _save_json_if_changed(path: Path, data: dict, actions: list, label: str) -> None:
    existing = read_text(path) if path.exists() else ""
    rendered = json.dumps(data, indent=2) + "\n"
    if existing.strip() == rendered.strip():
        actions.append(f"{label}: already configured")
        return
    backup = _backup(path)
    _write_preserving_mode(path, rendered)
    actions.append(f"{label}: updated" + (f" (backup {Path(backup).name})" if backup else ""))


# ---- per-agent writers ---------------------------------------------------

# The tool matcher our Claude PreToolUse guard is installed under. Shared by
# configure_claude (writer) and claude_hook_check (doctor) so the two can never drift.
CLAUDE_HOOK_MATCHER = "Edit|Write|MultiEdit|NotebookEdit"


def claude_hook_check() -> tuple[bool, str]:
    """Doctor check: is the Claude PreToolUse guard hook present, ours and current?

    PARSES ~/.claude/settings.json with the same matcher configure_claude writes and
    compares against guard_command("claude") — never a hardcoded string, because the
    nt and POSIX forms differ. Read-only; never raises on a malformed file.
    """
    settings = HOME / ".claude" / "settings.json"
    if not settings.exists():
        return (False, f"{settings} not configured — Claude Code creates it on first "
                       "run; `brain setup` then installs the guard")
    try:
        data = _load_json(settings)
    except (OSError, ValueError) as exc:
        return (False, f"parse error: {exc}")
    hooks = data.get("hooks")
    if not isinstance(hooks, dict) or "PreToolUse" not in hooks:
        return (False, f"settings.json has no hooks.PreToolUse object "
                       f"(run `brain setup` to install the guard)")
    pre = hooks.get("PreToolUse")
    if not isinstance(pre, list):
        return (False, f"hooks.PreToolUse is a {type(pre).__name__}, not a list")
    if not pre:
        return (False, f"no PreToolUse guard for {CLAUDE_HOOK_MATCHER} "
                       "(run `brain setup`)")
    expected = guard_command("claude")
    actual = []
    for entry in pre:
        if not isinstance(entry, dict) or entry.get("matcher") != CLAUDE_HOOK_MATCHER:
            continue
        for h in entry.get("hooks") or []:
            command = str(h.get("command", "")) if isinstance(h, dict) else ""
            if "guard" in command and "brain" in command:
                actual.append(command)
    if not actual:
        return (False, f"no PreToolUse guard for {CLAUDE_HOOK_MATCHER} "
                       "(run `brain setup`)")
    if len(actual) > 1:
        return (False, f"{len(actual)} PreToolUse guards for {CLAUDE_HOOK_MATCHER} "
                       f"({actual}) — remove the duplicates by hand; `brain setup` "
                       "will not (it stops rewriting once one correct entry exists)")
    if actual[0] != expected:
        return (False, f"stale guard command {actual[0]} (expected {expected})")
    return (True, "ok")


def _brief_url(agent: str) -> str:
    return mcp_http_url().removesuffix("/mcp") + f"/api/session/brief?format={agent}"


def session_brief_command(agent: str) -> str:
    """Shell command used by Claude/Codex SessionStart hooks; always fail-open."""
    curl = "curl.exe" if os.name == "nt" else "curl"
    token = "%BRAIN_SESSION_TOKEN%" if os.name == "nt" else "${BRAIN_SESSION_TOKEN}"
    return (f'{curl} -sS --max-time 1 -H "Authorization: Bearer {token}" '
            f'"{_brief_url(agent)}"')


def _is_brief_hook(hook) -> bool:
    command = str(hook.get("command", "")) if isinstance(hook, dict) else ""
    return "http://127.0.0.1:" in command and "/api/session/brief?format=" in command


def _merge_session_start_hook(path: Path, agent: str, actions: list, *,
                              dry_run: bool = False, create: bool = True) -> None:
    """Merge just our SessionStart command, preserving all other event hooks."""
    if not path.exists() and not create:
        return
    label = f"{agent} (SessionStart hook)"
    command = session_brief_command(agent)
    if dry_run:
        actions.append(f"{label}: would merge the session brief hook into {path}")
        return
    try:
        data = _load_json(path) if path.exists() else {}
    except (OSError, ValueError) as exc:
        actions.append(f"{label}: settings unreadable, skipped ({exc})")
        return
    hooks = data.get("hooks")
    if hooks is None:
        hooks = {}
        data["hooks"] = hooks
    elif not isinstance(hooks, dict):
        actions.append(f"{label}: hooks is not an object, skipped")
        return
    entries = hooks.get("SessionStart", [])
    if not isinstance(entries, list):
        actions.append(f"{label}: hooks.SessionStart is not a list, skipped")
        return

    updated = []
    current_found = False
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
            updated.append(entry)
            continue
        retained = []
        had_ours = False
        for hook in entry["hooks"]:
            if not _is_brief_hook(hook):
                retained.append(hook)
                continue
            had_ours = True
            if not current_found and hook.get("command") == command:
                retained.append(hook)
                current_found = True
        if had_ours and not retained:
            continue
        if had_ours:
            merged_entry = dict(entry)
            merged_entry["hooks"] = retained
            updated.append(merged_entry)
        else:
            updated.append(entry)

    if not current_found:
        updated.append({"matcher": "", "hooks": [
            {"type": "command", "command": command}]})
    if updated == entries:
        actions.append(f"{label}: already configured")
        return
    hooks["SessionStart"] = updated
    _save_json_if_changed(path, data, actions, label)


def claude_session_brief_hook_check() -> tuple[bool, str]:
    return _session_brief_hook_check(HOME / ".claude" / "settings.json", "claude")


def codex_session_brief_hook_check() -> tuple[bool, str]:
    return _session_brief_hook_check(HOME / ".codex" / "hooks.json", "codex")


def _session_brief_hook_check(path: Path, agent: str) -> tuple[bool, str]:
    if not path.exists():
        return (False, f"{path} not configured (run `brain setup`)")
    try:
        data = _load_json(path)
    except (OSError, ValueError) as exc:
        return (False, f"parse error: {exc}")
    hooks = data.get("hooks")
    if not isinstance(hooks, dict) or not isinstance(hooks.get("SessionStart"), list):
        return (False, "hooks.SessionStart missing (run `brain setup`)")
    expected = session_brief_command(agent)
    found = []
    for entry in hooks["SessionStart"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
            continue
        found.extend(hook.get("command") for hook in entry["hooks"]
                     if isinstance(hook, dict) and _is_brief_hook(hook))
    if found == [expected]:
        return (True, "ok")
    if not found:
        return (False, "no current Second Brain session brief hook (run `brain setup`)")
    return (False, f"expected one current session brief hook, found {found}")


def configure_claude(actions: list, dry_run: bool = False, stdio: bool = False) -> None:
    config = HOME / ".claude.json"
    data = _load_json(config)
    servers = data.setdefault("mcpServers", {})
    if stdio:
        entry = mcp_server_entry()
        wanted = {"command": entry["command"], "args": entry["args"],
                  "env": entry["env"], "description": entry["description"]}
    else:
        wanted = mcp_http_entry("claude")
    if servers.get("second-brain") == wanted:
        actions.append("claude (MCP): already configured")
    elif dry_run:
        actions.append(f"claude (MCP): would register second-brain in {config}")
    else:
        servers["second-brain"] = wanted
        _save_json_if_changed(config, data, actions, "claude (MCP)")

    settings = HOME / ".claude" / "settings.json"
    try:
        hooks_data = _load_json(settings)
    except (OSError, ValueError):
        actions.append("claude (hook): settings.json unreadable, skipped")
        return
    hooks_root = hooks_data.get("hooks")
    if hooks_root is None:
        hooks_root = {}
        hooks_data["hooks"] = hooks_root
    elif not isinstance(hooks_root, dict):
        actions.append("claude (hook): hooks is not an object, skipped")
        return
    pre = hooks_root.get("PreToolUse", [])
    if not isinstance(pre, list):
        actions.append("claude (hook): hooks.PreToolUse is not a list, skipped")
        return
    command = guard_command("claude")
    matcher = CLAUDE_HOOK_MATCHER

    def is_ours(entry) -> bool:
        """Recognise hooks we wrote earlier, including the previous command format.

        Matching on the shim path rather than the exact string means an upgrade that
        changes the arguments replaces the old hook instead of stacking a second one
        on the same matcher (which would run the guard twice).
        """
        return isinstance(entry, dict) and entry.get("matcher") == matcher and any(
            "guard" in str(h.get("command", "")) and "brain" in str(h.get("command", ""))
            for h in entry.get("hooks", []) if isinstance(h, dict)
        )

    if any(is_ours(e) and all(h.get("command") == command for h in e.get("hooks", [])
                               if isinstance(h, dict))
           for e in pre):
        actions.append("claude (hook): already configured")
    elif dry_run:
        actions.append("claude (hook): would add a PreToolUse guard")
    else:
        hooks_root["PreToolUse"] = [e for e in pre if not is_ours(e)]
        hooks_root["PreToolUse"].append(
            {"matcher": matcher,
             "hooks": [{"type": "command", "command": command}]})
        _save_json_if_changed(settings, hooks_data, actions, "claude (hook)")
    _merge_session_start_hook(settings, "claude", actions, dry_run=dry_run)


def configure_codex(actions: list, dry_run: bool = False, stdio: bool = False) -> None:
    config = HOME / ".codex" / "config.toml"
    node = find_cli("codex")
    entry = mcp_server_entry()
    # json.dumps renders a valid TOML basic string, including the `\\` a Windows
    # path needs — an unescaped `C:\Users\...` is a broken TOML file.
    if node is None:
        actions.append("codex (MCP): CLI not installed, skipped")
    else:
        if stdio:
            block = (
                "\n[mcp_servers.second-brain]\n"
                "enabled = true\n"
                f"command = {json.dumps(entry['command'])}\n"
                f"args = [ {json.dumps(entry['args'][0])} ]\n"
                f"cwd = {json.dumps(str(paths.vault_path()))}\n"
                "\n[mcp_servers.second-brain.env]\n"
                f"SECOND_BRAIN_VAULT = {json.dumps(str(paths.vault_path()))}\n"
            )
        else:
            http_entry = mcp_http_entry("codex")
            block = (
                "\n[mcp_servers.second-brain]\n"
                "enabled = true\n"
                f"url = {json.dumps(http_entry['url'])}\n"
                f"bearer_token_env_var = {json.dumps(http_entry['bearer_token_env_var'])}\n"
                "startup_timeout_sec = 10\n"
                "tool_timeout_sec = 30\n"
            )
        if dry_run:
            actions.append(f"codex (MCP): would write [mcp_servers.second-brain] into {config}")
        else:
            existing = read_text(config) if config.exists() else ""
            # Section-level surgery also removes the old nested env table when moving
            # from stdio to HTTP, preventing TOML duplicates on the next run.
            prefix = "[mcp_servers.second-brain"
            kept, skipping = [], False
            for line in existing.split("\n"):
                if line.startswith(prefix):
                    skipping = True
                    continue
                if skipping and line.startswith("["):
                    skipping = False
                if not skipping:
                    kept.append(line)
            stripped = "\n".join(kept).rstrip("\n")
            updated = (stripped + "\n" + block) if stripped else block.lstrip("\n")
            if updated.strip() == existing.strip():
                actions.append("codex (MCP): already configured")
            else:
                # A malformed config bricks Codex, so validate the complete result.
                try:
                    tomllib.loads(updated)
                except tomllib.TOMLDecodeError as exc:
                    raise ValueError(f"refusing to write {config}: rendered content is not valid "
                                     f"TOML ({exc}); existing file left untouched") from exc
                backup = _backup(config)
                _write_preserving_mode(config, updated)
                actions.append("codex (MCP): updated" +
                               (f" (backup {Path(backup).name})" if backup else ""))

    hooks_path = HOME / ".codex" / "hooks.json"
    _merge_session_start_hook(hooks_path, "codex", actions, dry_run=dry_run,
                              create=node is not None)


def configure_opencode(actions: list, dry_run: bool = False, stdio: bool = False) -> None:
    config = HOME / ".config" / "opencode" / "opencode.json"
    if not config.exists() and not (HOME / ".config" / "opencode").is_dir():
        actions.append("opencode (MCP): not installed, skipped")
        return
    data = _load_json(config) if config.exists() else {"$schema": "https://opencode.ai/config.json"}
    if stdio:
        entry = mcp_server_entry()
        data.setdefault("mcp", {})["second-brain"] = {
            "type": "local", "command": [entry["command"], entry["args"][0]],
            "enabled": True,
        }
    else:
        data.setdefault("mcp", {})["second-brain"] = mcp_http_entry("opencode")
    # Rewrite any stale pointer to this vault's own instruction files, so a move of the
    # vault (or a Windows-era path) heals on the next `brain setup` instead of lingering.
    owned = {("AGENTS.md",): str(paths.vault_path() / "AGENTS.md"),
             (const.L0_NAME,): str(paths.vault_path() / "meta" / const.L0_NAME),
             ("agent_instructions.md",): str(paths.vault_path() / "meta" / "agent_instructions.md")}
    instructions, seen = [], set()
    for entry in data.get("instructions", []) or []:
        name = Path(str(entry)).name
        for names, canonical in owned.items():
            if name in names:
                entry = canonical
                break
        if entry not in seen:
            seen.add(entry)
            instructions.append(entry)
    for canonical in owned.values():
        if canonical not in seen:
            instructions.append(canonical)
    data["instructions"] = instructions
    if dry_run:
        actions.append(f"opencode (MCP): would register second-brain in {config}")
        return
    _save_json_if_changed(config, data, actions, "opencode (MCP)")
    install_plugin(actions, dry_run=dry_run)


def install_plugin(actions: list, dry_run: bool = False) -> None:
    """Install the enforcement plugin that runs `brain guard` before every edit.

    Generated from here so the plugin can never lag behind the CLI it calls.
    """
    plugin_dir = HOME / ".config" / "opencode" / "plugin"
    if not (HOME / ".config" / "opencode").is_dir():
        actions.append("guard plugin: opencode not installed, skipped")
        return
    target = plugin_dir / "brain-guard.js"
    body = OPENCODE_PLUGIN.replace(
        "http://127.0.0.1:8000", mcp_http_url().removesuffix("/mcp"))
    if target.exists() and read_text(target) == body:
        actions.append("guard plugin: up to date")
        return
    if dry_run:
        actions.append(f"guard plugin: would write {target}")
        return
    plugin_dir.mkdir(parents=True, exist_ok=True)
    _backup(target)
    _write_preserving_mode(target, body)
    actions.append(f"guard plugin: installed at {target}")


def configure_gemini(actions: list, dry_run: bool = False) -> None:
    config = HOME / ".gemini" / "config" / "mcp_config.json"
    if not config.exists() and not (HOME / ".gemini").is_dir():
        actions.append("gemini/agy (MCP): not installed, skipped")
        return
    data = _load_json(config) if config.exists() else {}
    entry = mcp_server_entry()
    data.setdefault("mcpServers", {})["second-brain"] = {
        "command": entry["command"],
        "args": entry["args"],
        "env": entry["env"],
    }
    if dry_run:
        actions.append(f"gemini/agy (MCP): would register second-brain in {config}")
        return
    _save_json_if_changed(config, data, actions, "gemini/agy (MCP)")


def configure_qoder(actions: list, dry_run: bool = False) -> None:
    """Qoder CLI reads MCP servers from ~/.qoder/settings.json (user scope)."""
    config = HOME / ".qoder" / "settings.json"
    if not installed("qoder") and not config.exists():
        actions.append("qoder (MCP): not installed, skipped")
        return
    data = _load_json(config) if config.exists() else {}
    entry = mcp_server_entry()
    data.setdefault("mcpServers", {})["second-brain"] = {
        "command": entry["command"],
        "args": entry["args"],
        "env": entry["env"],
    }
    if dry_run:
        actions.append(f"qoder (MCP): would register second-brain in {config}")
        return
    _save_json_if_changed(config, data, actions, "qoder (MCP)")


def configure_crush(actions: list, dry_run: bool = False) -> None:
    config = HOME / ".config" / "crush" / "crush.json"
    if not installed("crush") and not config.exists():
        actions.append("crush (MCP): not installed, skipped")
        return
    data = _load_json(config) if config.exists() else {}
    entry = mcp_server_entry()
    data.setdefault("mcp", {})["second-brain"] = {
        "type": "stdio",
        "command": entry["command"],
        "args": entry["args"],
        "env": entry["env"],
    }
    if dry_run:
        actions.append(f"crush (MCP): would register second-brain in {config}")
        return
    _save_json_if_changed(config, data, actions, "crush (MCP)")


def configure_repo(actions: list, dry_run: bool = False, stdio: bool = False) -> None:
    """Vault-local pointers plus the global skill, read by every agent."""
    install_skill(actions, dry_run=dry_run)
    mcp_json = paths.vault_path() / ".mcp.json"
    data = _load_json(mcp_json)
    if stdio:
        entry = mcp_server_entry()
        wanted = {"command": entry["command"], "args": entry["args"], "env": entry["env"]}
    else:
        wanted = mcp_http_entry("claude")
    data.setdefault("mcpServers", {})["second-brain"] = wanted
    if dry_run:
        actions.append(f"repo .mcp.json: would register second-brain in {mcp_json}")
    else:
        _save_json_if_changed(mcp_json, data, actions, "repo .mcp.json")

    agents_md = paths.vault_path() / "AGENTS.md"
    content = bootstrap_brief()
    if agents_md.exists() and read_text(agents_md).strip() == content.strip():
        actions.append("AGENTS.md: up to date")
    elif dry_run:
        actions.append("AGENTS.md: would regenerate")
    else:
        _write_preserving_mode(agents_md, content)
        actions.append("AGENTS.md: written")


def configure_projects(actions: list, dry_run: bool = False) -> None:
    """Wire every registered project, not just this one.

    Bringing the brain to a project used to mean re-running `workspaces bind` per
    directory, which is exactly the per-project chore this is supposed to remove. One
    `brain setup` now walks the registry and installs the pointer and the skill in each
    bound project, so a project added months ago is brought up to date too.
    """
    seen = set()
    for slug in ws_mod.all_slugs():
        if slug == const.GLOBAL_WORKSPACE:
            continue
        raw = str(ws_mod.entry(slug).get("path") or "")
        if not raw:
            continue
        root = Path(raw).expanduser()
        if str(root) in seen or not root.is_dir():
            continue
        seen.add(str(root))
        if root.resolve() == Path(paths.vault_path()).resolve():
            # The vault's own AGENTS.md *is* the generated brief (see configure_repo),
            # so appending a pointer to it would duplicate the whole document.
            continue
        actions.append(f"project '{slug}': {root}")
        actions.extend(ws_mod.add_pointer(slug, str(root), dry_run=dry_run))


CONFIGURERS = {
    "claude": configure_claude,
    "codex": configure_codex,
    "opencode": configure_opencode,
    "gemini": configure_gemini,
    "agy": configure_gemini,
    "qoder": configure_qoder,
    "crush": configure_crush,
}


def configure(targets=None, dry_run: bool = False, stdio: bool = False,
              transport: str | None = None) -> list:
    """Configure every detected agent (or an explicit list). Returns action lines."""
    if transport is not None:
        if transport not in ("http", "stdio"):
            raise ValueError("transport must be 'http' or 'stdio'")
        stdio = transport == "stdio"
    actions = []
    names = list(targets) if targets else [n for n in CONFIGURERS if installed(n)]
    if not names:
        actions.append("no agent CLIs detected on PATH")
    done_names, done_writers = set(), set()
    for name in names:
        canonical = const.AGENT_ALIASES.get(name.lower(), name.lower())
        writer = CONFIGURERS.get(canonical) or CONFIGURERS.get(name.lower())
        if canonical in done_names:
            continue
        # Two CLIs can share one config file (`gemini` and the Antigravity `agy` both
        # read ~/.gemini). Running the same writer twice would report the work twice and
        # double-back up the file.
        if writer is not None and writer in done_writers:
            done_names.add(canonical)
            continue
        done_names.add(canonical)
        if not writer:
            actions.append(f"{name}: no configurator (use `brain bootstrap` for a paste-in brief)")
            continue
        done_writers.add(writer)
        try:
            if writer in (configure_claude, configure_codex, configure_opencode):
                writer(actions, dry_run=dry_run, stdio=stdio)
            else:
                writer(actions, dry_run=dry_run)
        except (OSError, ValueError) as exc:
            actions.append(f"{name}: FAILED ({exc})")
    try:
        configure_repo(actions, dry_run=dry_run, stdio=stdio)
    except (OSError, ValueError) as exc:
        actions.append(f"repo config: FAILED ({exc})")
    return actions


# ---- the PATH shim ------------------------------------------------------


def shim_path() -> Path:
    return HOME / ".local" / "bin" / ("brain.cmd" if os.name == "nt" else "brain")


def shim_paths() -> list:
    """Every shim file this host needs: `.cmd` for cmd.exe, `.ps1` for PowerShell."""
    if os.name == "nt":
        return [HOME / ".local" / "bin" / "brain.cmd", HOME / ".local" / "bin" / "brain.ps1"]
    return [HOME / ".local" / "bin" / "brain"]


def shim_body() -> str:
    engine = paths.vault_path() / "engine.py"
    if os.name == "nt":
        return (
            "@echo off\r\n"
            f'set SECOND_BRAIN_VAULT={paths.vault_path()}\r\n'
            f'python "{engine}" %*\r\n'
        )
    return (
        "#!/bin/sh\n"
        "# Second Brain shim. Any agent that can run a shell command can use the brain.\n"
        f'export SECOND_BRAIN_VAULT="${{SECOND_BRAIN_VAULT:-{paths.vault_path()}}}"\n'
        f'exec "{shutil.which("python3") or "python3"}" "{engine}" "$@"\n'
    )


def ps1_body() -> str:
    """PowerShell twin of the .cmd shim: `brain.ps1 <args>` from any pwsh prompt."""
    engine = paths.vault_path() / "engine.py"
    return (
        "# Second Brain shim for PowerShell.\r\n"
        f'$env:SECOND_BRAIN_VAULT = "{paths.vault_path()}"\r\n'
        f'& python "{engine}" @args\r\n'
        "exit $LASTEXITCODE\r\n"
    )


def install_shim(dry_run: bool = False) -> list:
    actions = []
    for target in shim_paths():
        body = ps1_body() if target.suffix == ".ps1" else shim_body()
        # read_text applies universal newlines, so compare newline-normalised or a
        # CRLF body never reads back equal and every run rewrites the shim.
        if target.exists() and read_text(target) == body.replace("\r\n", "\n"):
            actions.append(f"shim: already installed at {target}")
            continue
        if dry_run:
            actions.append(f"shim: would write {target}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_preserving_mode(target, body)
        os.chmod(target, 0o755)
        actions.append(f"shim: installed at {target}")
    actions.extend(path_note())
    return actions


def path_note() -> list:
    """One copy-pasteable command when the bin dir is not on PATH — not a vague
    'add it to PATH'."""
    bin_dir = str(shim_path().parent)
    if bin_dir.lower() in (p.lower() for p in os.environ.get("PATH", "").split(os.pathsep)):
        return []
    if os.name == "nt":
        cmd = ('[Environment]::SetEnvironmentVariable("Path", '
               f'[Environment]::GetEnvironmentVariable("Path", "User") + ";{bin_dir}", '
               '"User")')
    else:
        cmd = f"echo 'export PATH=\"{bin_dir}:$PATH\"' >> ~/.profile"
    return [f"NOTE: {bin_dir} is not on PATH; run this once: {cmd}"]


def shim_on_path() -> bool:
    """True when `brain` resolves from PATH — the universal access layer."""
    return bool(shutil.which("brain"))


def guard_command(agent: str = "") -> str:
    """The enforcement hook command any agent with command hooks can call.

    Written as a shell conditional on purpose: a missing shim must not turn every tool
    call into a failure (the hook would block work for the wrong reason), but a real
    refusal must still propagate as a non-zero exit.
    """
    shim = shim_path()
    who = agent or "unknown"
    # `--stdin-json`: the client pipes the tool payload in, so the guard can refuse the
    # exact file that is leased by somebody else instead of blocking every write.
    tail = f"guard --agent {who} --stdin-json"
    # Fail open when the shim is missing, on either platform: a shell conditional
    # that never invokes the guard exits 0, so a not-yet-installed brain cannot
    # block every tool call.
    if os.name == "nt":
        return f'if exist "{shim}" "{shim}" {tail}'
    return f'if [ -x "{shim}" ]; then "{shim}" {tail}; fi'


OPENCODE_PLUGIN = r'''/**
 * brain-guard — checks live file leases and requires a session for detached runners.
 *
 * Generated by `brain setup` from brain/agents.py; the logic lives in the CLI it
 * calls (`brain guard`), which resolves the workspace from the cwd, so this file
 * never needs to know where the vault or the project lives.
 *
 * Read-only tools always pass. Session lifecycle commands always pass, or you could
 * never open the session that clears the guard. `BRAIN_BYPASS=1` steps over the guard
 * only while trust is in bootstrap mode, and only the engine decides that: it knows the
 * trust mode, and it books the step to the event stream as self-granted. After trust is
 * installed a human mints one with `brain bypass-grant`.
 */
import { spawnSync } from "node:child_process"

const BRAIN = process.env.BRAIN_BIN || `${process.env.HOME}/.local/bin/brain`
const READONLY = new Set(["read", "glob", "grep", "list", "webfetch", "websearch", "skill"])
const CLEARANCE = /\bbrain\s+(start|end|guard|whoami|brief|bootstrap)\b/
// Read-only git inspection: every && / ; / || segment must be a non-mutating
// git subcommand. Deliberately excludes pull/push/merge/checkout/add/commit/reset/clean.
const READONLY_GIT = /^\s*git(\s+-C\s+\S+)*\s+(fetch|log|diff|status|rev-parse|show|ls-files|ls-remote|branch|tag|remote|grep|blame|stash\s+list|count-objects|verify-pack|var)\b/
// Second Brain session lifecycle + read-only query tools always pass, so detached
// runners can open/close sessions. Interactive work does not need a session.
const BRAIN_PASS = /^second-brain_brain_(start|end|update|reserve|check_files|whoami|brief|status|recall|read|tasks|sessions|runs|specs|next|route|verify|related|workspaces|doctor)\b/

async function loadBrief() {
  const token = process.env.BRAIN_SESSION_TOKEN
  const response = await fetch("http://127.0.0.1:8000/api/session/brief?format=plain", {
    headers: token ? { Authorization: "Bearer " + token } : {},
    signal: AbortSignal.timeout(1000),
  })
  if (!response.ok) return ""
  return (await response.text()).trim()
}

export default async () => {
  let brief = ""
  try {
    brief = await loadBrief()
  } catch {
    // A stopped server or an expired token must never prevent OpenCode from starting.
  }
  const briefInjectedSessions = new Set()
  return {
  "chat.message": async (input, output) => {
    const sessionID = input && input.sessionID || "__plugin__"
    if (briefInjectedSessions.has(sessionID) || !brief || !Array.isArray(output && output.parts)) return
    output.parts.unshift({
      type: "text",
      text: `[Second Brain brief]\n${brief}\n\n`,
      synthetic: true,
    })
    briefInjectedSessions.add(sessionID)
  },
  "tool.execute.before": async (input, output) => {
    if (READONLY.has(input.tool)) return
    if (BRAIN_PASS.test(input.tool)) return
    // No BRAIN_BYPASS check here on purpose. The engine's own gate is mode-aware -- it
    // honours BRAIN_BYPASS=1 only before trust is installed, and spends a signed grant
    // after -- and it writes down which one happened. A short-circuit in this file would
    // keep working after the boundary became real, which is the opposite of a bypass.
    if (input.tool === "bash") {
      const cmd = (output.args && output.args.command) || ""
      // Clearance must always be reachable, or the guard deadlocks the session.
      if (CLEARANCE.test(cmd)) return
      // Read-only git inspection needs no session (fetch/log/diff/status/...).
      const segments = cmd.split(/&&|\|\||;/)
      if (segments.length > 0 && segments.every((s) => READONLY_GIT.test(s))) return
    }
    // Pass the target path when the tool exposes one, so a lease held on a *different*
    // file does not block this edit.
    const args = (output && output.args) || {}
    const path = args.filePath || args.path || args.file_path || args.filename
    const argv = ["guard", "--agent", "opencode"]
    if (path) argv.push("--files", path)
    const res = spawnSync(BRAIN, argv, {
      cwd: process.cwd(),
      encoding: "utf8",
      timeout: 15000,
    })
    if (res.error) return // brain not installed => fail open
    if (res.status !== 0) {
      throw new Error((res.stderr || "").trim() || "[brain-guard] blocked")
    }
  },
  }
}
'''


# ---- the skill (the layer every modern agent discovers on its own) -------

SKILL_NAME = "second-brain"
SKILL_MARK = "name: second-brain"


def skill_body() -> str:
    """A `SKILL.md` that makes the brain self-announcing.

    Skills are the one integration point that needs no config file, no restart and no
    per-agent wiring: Freebuff/Codebuff, Claude Code, Qoder and anything else following
    the convention scan `.agents/skills/`, `~/.agents/skills/` and their own skill
    directories on their own and let the model load a skill by name when the description
    matches. So this file is written
    for the model to read, in the model's own vocabulary, and the description is
    loaded with the triggers that mean "this task is about shared state".
    """
    return f'''---
name: {SKILL_NAME}
description: >-
  Shared memory, task board and multi-agent coordination for this machine. Load this
  at the start of any non-trivial coding task, and any time the user mentions the
  second brain, "the brain", other agents, handoffs, file leases, claims, workspaces,
  who is working on what, what we already learned/decided, or resuming previous work.
  It explains how to read the knowledge other agents recorded and how to record yours
  so nothing is re-derived twice.
---

# Second Brain — shared memory for coding agents

Every agent on this machine (Codex, Claude Code, opencode, Antigravity, Qoder, Freebuff, …)
reads and writes one vault. What one agent proves, the next one recalls instead of
re-discovering. Vault: `{paths.vault_path()}`

## Do this first

```bash
brain whoami          # which agent + workspace the brain sees (workspace comes from cwd)
brain brief           # your context: open leases, board, recent notes, top claims
```

If `brain` is not on PATH, use `python3 {paths.vault_path() / "engine.py"} <command>`.

## The loop

For interactive work with a person in the prompt, read `brain brief`, then edit and
test directly. Do not create a task or session just to authorize that work. The guard
still checks the target path and refuses if a detached runner holds a conflicting lease.

For detached/background work, use the strict flow:

1. **Claim before you build.** `brain start --agent <you> --task "..." --files a.py,b.py`
   opens a session and leases the files you will write. A lease another agent already
   holds is **refused**. Dispatch sets `BRAIN_EXECUTION_MODE=detached`, and the guard
   requires the runner's own session.
2. **Check before you touch.** `brain check-files path1 path2` before editing files you
   did not lease.
3. **Ask the knowledge base first.** `brain recall "how does auth work"` (BM25 over
   every claim, spec, task and note). Cheaper and more accurate than re-deriving it.
4. **Post while you work.** `brain post "..."` is a live scratchpad the other agents
   see immediately — findings, blockers, "I am about to change the schema".
5. **Record what you proved.** `brain claim "..." --source <file-or-command> --confidence
   0.9` for anything durable — confidence is a number, not a word. Claims are the actual
   knowledge base; `--global` shares one with every workspace.
6. **Hand off explicitly.** `brain end <session-id> --summary "..." --test-status
   "pytest: 12 passed" --target-agent <next>`. A card cannot move to `done` without a
   finished session that recorded a test status or a handoff.

## Workspaces (how knowledge stays separated)

The workspace is **auto-detected from your cwd** — a `.brain-workspace` marker,
`git config brain.workspace`, or the registered project path. Work on a project lands
in that project's workspace and is invisible to unrelated ones; `global` holds truth
shared by everything. Override with `brain ... --workspace <slug>`, list them with
`brain workspaces`.

## Board

`brain tasks` shows the kanban. `brain next` says what to do now. `brain move <id>
<status>` advances a card: `backlog -> planning -> running -> review -> done`.

## Rules that are enforced, not suggested

- detached writes without a session **of their own** are blocked (`brain guard`); direct
  interactive work can skip the session but cannot overwrite another runner's live
  lease. `BRAIN_BYPASS=1` steps over that only
  while trust is in bootstrap mode (`brain attest` says which mode you are in), and the
  brain books it as self-granted rather than human-authorised; after trust is installed
  the only way over is a human minting you a single-use token with `brain bypass-grant`.
- leasing a file another live agent holds is refused — parallel work on *different*
  files is allowed and is the normal case
- a card cannot reach `done` without review evidence

Run `brain bootstrap` for the long form, `brain doctor` if anything looks wrong.
'''


def skill_dirs(project_root: str = "") -> list:
    """Where a SKILL.md is discovered, project-local first.

    Project-local wins for two reasons: it is always searched (home skills depend on an
    `includeHomeSkills` setting in some clients), and it travels with the repo, so a
    teammate or a fresh clone gets the integration without running anything.
    """
    dirs = []
    if project_root:
        root = Path(project_root).expanduser()
        dirs += [root / ".agents" / "skills", root / ".claude" / "skills",
                 root / ".qoder" / "skills"]
    dirs += [HOME / ".agents" / "skills", HOME / ".claude" / "skills",
             HOME / ".qoder" / "skills", HOME / ".gemini" / "config" / "skills"]
    return [d / SKILL_NAME for d in dirs]


def install_skill(actions: list, dry_run: bool = False, project_root: str = "") -> None:
    """Write the skill everywhere it will be picked up. Idempotent."""
    body = skill_body()
    project_root = str(Path(project_root).expanduser()) if project_root else ""
    for directory in skill_dirs(project_root):
        target = directory / "SKILL.md"
        inside_project = bool(project_root) and str(target).startswith(project_root + os.sep)
        label = (f"project skill ({Path(project_root).name})" if inside_project else "skill")
        if target.exists() and read_text(target) == body:
            actions.append(f"{label}: {target} up to date")
            continue
        if dry_run:
            actions.append(f"{label}: would write {target}")
            continue
        try:
            _backup(target)
            _write_preserving_mode(target, body)
            actions.append(f"{label}: installed at {target}")
        except OSError as exc:
            actions.append(f"{label}: FAILED ({exc})")


def skill_targets() -> list:
    """Paths that should exist for the "any agent finds the brain" promise to hold."""
    return [d / "SKILL.md" for d in skill_dirs()]


def skill_installed() -> bool:
    """True when at least one global skill copy is present and current."""
    body = skill_body()
    return any(p.exists() and read_text(p) == body for p in skill_targets())


# ---- the paste-in brief --------------------------------------------------


def bootstrap_brief(agent: str = "", workspace: str = "") -> str:
    """One text block that teaches any agent how to use the brain.

    Written to AGENTS.md, served at /agent/bootstrap, and printed by `brain bootstrap`,
    so hosted agents with no local config still get the full protocol.
    """
    detected = workspace or "auto-detected from your cwd"
    return f"""# Second Brain — agent integration

Shared memory + task board + coordination for every coding agent on this machine.
Vault: `{paths.vault_path()}`  |  Generated {now()} by `brain setup`; do not edit by hand.

## If you are reading this you are already connected

There is nothing to configure. One of these brought you here:

* the `second-brain` **skill** in `.agents/skills/`, `~/.agents/skills/`, `~/.qoder/skills/`
  or your client's own skill directory — your client discovered it on its own
* the **MCP** server `second-brain`
* the `brain` command on `PATH`
* this file, because it was pasted in

## Zero-config access

```bash
brain status                      # health, board, leases, L0 budget
brain whoami                      # your agent + workspace, as the brain sees it
brain brief                       # context for interactive work
brain post "note for other agents"      # scratchpad, visible to everyone
brain recall "how does auth work"       # knowledge written by other agents
```

If `brain` is not on PATH, call the engine directly:
`python3 {paths.vault_path() / "engine.py"} <command>`.

## Interactive vs detached work

For interactive work with a person in the prompt, read `brain brief`, then edit and
test directly. Do not create a card or session just to authorize the work. The guard
still refuses target paths held by a live detached lease.

For detached/background work, use `brain dispatch`; it opens the task session and
leases the declared files. Dispatch sets `BRAIN_EXECUTION_MODE=detached`, so the guard
requires the runner's own session. If launching a runner manually, open a session with
`brain start --agent <you> --task "..." --files a.py,b.py` first.

Use `brain claim "..." --source <path-or-receipt>` for durable facts in either mode.
Detached sessions hand off with `brain end <id> --target-agent <next> --test-status
"..."`. Detached cards move `backlog -> planning -> running -> review -> done`, and
`done` requires review evidence.

## Workspaces

Work is auto-scoped: the workspace is detected from your cwd (a `.brain-workspace`
marker or `git config brain.workspace`), so what you write about JARVIS stays in the
JARVIS workspace. Claims written with `--global` are shared with every workspace.
Your brief prints them as two labelled sections. Detected workspace: `{detected}`.

## MCP (if your agent supports it)

`brain setup` writes the server entry into Claude, Codex, opencode, Gemini/Antigravity,
Qoder and Crush configs automatically, and installs the skill everywhere it is discovered.
The server is `second-brain` and is started with:

```
{json.dumps(mcp_server_entry()["args"][0])}
```

`brain doctor` verifies all of the above end to end.
"""


# ---- shared PATH env for dispatched agents -------------------------------


def child_env(workspace: str = "") -> dict:
    """Environment every dispatched agent inherits so it lands in the right workspace."""
    env = dict(os.environ)
    env["SECOND_BRAIN_VAULT"] = str(paths.vault_path())
    env["BRAIN_EXECUTION_MODE"] = "detached"
    if workspace:
        env["SECOND_BRAIN_WORKSPACE"] = ws_mod.resolve_alias(workspace)
    bin_dir = str(shim_path().parent)
    if bin_dir not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
    return env


def write_user_vault_pointer(dry_run: bool = False) -> list:
    """Mirror the vault location to ~/.config/second-brain/vault for the shim."""
    if USER_CONFIG.exists() and read_text(USER_CONFIG).strip() == str(paths.vault_path()):
        return []
    if dry_run:
        return [f"vault pointer: would write {USER_CONFIG}"]
    _write_preserving_mode(USER_CONFIG, str(paths.vault_path()) + "\n")
    return [f"vault pointer: {USER_CONFIG} -> {paths.vault_path()}"]
