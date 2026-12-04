# Second Brain Drift Fixes, 5-Arm Circuit Breaker & Capability-Brokered Sealed Secrets Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate all `brain doctor` and `SKILL.md` drift plus import-time `VAULT` coupling in `second-brain`, and implement Munder Difflin's 5-arm `CircuitBreaker` and capability-brokered `sealed_secrets` + loopback `IntegrationBroker`.

**Architecture:**
1. Refactor `brain/paths.py` and its callers so `vault_path()` resolves dynamically instead of freezing `VAULT` at import time, add multi-host `paths` support in `brain/workspaces.py`, extend `agents.skill_dirs()` to include `~/.gemini/config/skills`, and reconcile stale host configs via `brain setup`.
2. Add `brain/breaker.py` (5-arm stateful circuit breaker persisted per workspace) wired into `brain/daemon.py`, `brain/cli.py` (`guard` + `breaker`), `brain/http.py`, and `mcp/brain_mcp.py`.
3. Add `brain/sealed_secrets.py` (AES-256-GCM `s1:` envelopes bound to `ref` + `SecretUse`, master key sealed in `.trust/secrets.key`) and `brain/broker.py` (loopback HTTP capability proxy wired into `brain/http.py`, `brain/dispatch.py`, `brain/agents.py`, and `brain/cli.py`).

**Tech Stack:** Python 3.11+ (`mcp/.venv/Scripts/python.exe` with `cryptography`, `mcp<2`), SQLite/JSON/Markdown vault storage, stdlib `ThreadingHTTPServer`, `unittest`.

## Global Constraints

- **Vault safety:** Every test module MUST import `tests.harness` before importing any `brain.*` or `mcp.*` module so tests never read or lock the live vault at `D:\projects\second-brain`.
- **Fail-closed security:** `brain/sealed_secrets.py` MUST bind every ciphertext to `(ref, SecretUse)` and refuse opening `held` / `held-env` secrets directly. `brain/broker.py` MUST bind only to `127.0.0.1`, verify per-worker capability tokens with `hmac.compare_digest`, reject `scheme://`, `//`, and `..` path traversal after URL-decoding, strip auth/cookie/hop-by-hop headers, disable automatic redirects, and never return raw secret values from API/MCP endpoints.
- **Zero regressions:** Existing `unittest` suites under `D:\projects\second-brain\tests` must pass alongside all new tests, and `engine.py doctor` must pass `23/23` checks on Windows without breaking Linux `/mnt/...` compatibility.
- **Test interpreter:** Always run Python tests with `D:\projects\second-brain\mcp\.venv\Scripts\python.exe -m unittest ...` from `D:\projects\second-brain`.

---

### Task 1: Dynamic `VAULT` Resolution & Test Isolation (`brain/paths.py`, `brain/http.py`, `mcp/`, `tests/`)

**Files:**
- Modify: `brain/paths.py:16-85,514-555`
- Modify: `brain/http.py:30-42`
- Modify: `brain/agents.py:25-35` (and helper `_vault()` for dynamic lookup)
- Modify: `mcp/brain_mcp.py:1-37`
- Modify: `mcp/brain_mcp_http.py:30-55`
- Modify: `tests/test_agents.py:97-115`
- Modify: `tests/test_mcp_readonly.py:1-39`
- Test: `tests/test_paths_dynamic_vault.py`

**Interfaces:**
- Produces: `brain.paths.vault_path() -> Path` (always dynamically resolves `$SECOND_BRAIN_VAULT` -> `~/.config/second-brain/vault` -> repo root), `brain.paths.__getattr__("VAULT") -> Path` (dynamic compatibility accessor), `brain.http.dist_dir() -> Path`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_paths_dynamic_vault.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_paths_dynamic_vault -v`
Expected: FAIL (`paths.VAULT`, `paths.meta_path()` still return the import-time `_TMP` vault, and `http.dist_dir` does not exist).

- [ ] **Step 3: Refactor `brain/paths.py`, `brain/http.py`, `brain/agents.py`, `mcp/brain_mcp.py`, and `mcp/brain_mcp_http.py`**

In `brain/paths.py`:
- Remove the eager `VAULT = vault_path()` binding at line 41.
- Add `__getattr__`:

```python
def __getattr__(name: str):
    if name == "VAULT":
        return vault_path()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
```

- Update `meta_path()`, `workspaces_root()`, `lock_status()`, `lock()`, and `usable_cwd()` inside `brain/paths.py` to call `vault_path()` instead of referencing `VAULT`.
- In `brain/http.py`, replace `DIST_DIR = VAULT / "dist"` with:

```python
def dist_dir() -> Path:
    return paths.vault_path() / "dist"
```

and replace all `DIST_DIR` references inside `brain/http.py` with `dist_dir()`, and `VAULT` references with `paths.vault_path()`.
- In `brain/agents.py`, `brain/board.py`, `brain/store.py`, `brain/cli.py`, `brain/daemon.py`, `brain/dispatch.py`, `brain/workspaces.py`, `brain/witness.py`, `brain/service.py`, `brain/coordination.py`, `brain/evidence.py`, `brain/grants.py`, `brain/invariants.py`, `brain/knowledge.py`, `brain/l0.py`, `brain/maintenance.py`, `brain/squad.py`, `brain/vcs.py`, `brain/attest.py`, `brain/app.py`, and `engine.py`:
  - Replace `from .paths import VAULT` with `from . import paths` + `paths.vault_path()` (for `board.py` and `store.py`, add `__getattr__` returning `paths.vault_path()` when `name == "VAULT"` so existing tests reading `board.VAULT` / `store.VAULT` keep working).
  - In `tests/test_agents.py:104`, replace `unittest.mock.patch.object(agents, "VAULT", Path(case))` with `unittest.mock.patch.object(paths, "vault_path", return_value=Path(case))` (importing `paths` from `brain`).
- In `mcp/brain_mcp.py`:
  - Update module docstring from `Tools (30):` to `Tools (38):` (listing `brain_wait`, `brain_squad`, `brain_role`, `brain_models`, `brain_brief`, `brain_guard`? Wait — list the exact 38 registered `@mcp.tool()` functions).
  - Resolve `DEFAULT_VAULT` only for `sys.path.insert(0, os.environ.get("SECOND_BRAIN_VAULT", DEFAULT_VAULT))` and expose `def __getattr__(name):` for `VAULT` -> `paths.vault_path()` instead of freezing `VAULT` at module level.
- In `mcp/brain_mcp_http.py`:
  - Replace static `VAULT = Path(...)` with a dynamic `def _vault() -> Path:` reading `SECOND_BRAIN_VAULT` (falling back to `DEFAULT_VAULT`) plus `__getattr__("VAULT")` returning `_vault()`, so `tests/test_http_shim_parity.py` reading `shim.VAULT` still works.
- In `tests/test_mcp_readonly.py`:
  - Import `tests.harness as h` at the top of the file before importing `brain_mcp`, so `test_mcp_readonly` never touches the live vault `.lock`.

- [ ] **Step 4: Run tests to verify they pass together in one process**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_paths_dynamic_vault tests.test_mcp_readonly tests.test_mcp_lock_scope tests.test_http_shim_parity tests.test_agents -v`
Expected: All tests PASS without `AssertionError: harness failed to redirect the vault`.

- [ ] **Step 5: Commit**

```bash
git add brain/ mcp/ tests/test_paths_dynamic_vault.py tests/test_mcp_readonly.py tests/test_agents.py engine.py
git commit -m "fix(paths): resolve VAULT dynamically and isolate test_mcp_readonly"
```

---

### Task 2: Cross-Host Workspace Paths & `doctor` Workspace Check (`brain/workspaces.py`, `meta/workspaces.json`)

**Files:**
- Modify: `brain/workspaces.py:140-175,332-395`
- Modify: `meta/workspaces.json`
- Test: `tests/test_workspaces.py`

**Interfaces:**
- Consumes: `brain.paths.vault_path()` (Task 1)
- Produces: `brain.workspaces.entry_paths(slug: str) -> list[str]`, `brain.workspaces.active_path(slug: str) -> str`, updated `registered_path_problem(slug: str) -> str` and `_from_path(start: Path) -> str`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_workspaces.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_workspaces -v`
Expected: FAIL (`AttributeError: module 'brain.workspaces' has no attribute 'active_path'`).

- [ ] **Step 3: Implement `entry_paths`, `active_path`, and update `registered_path_problem`, `_from_path`, `register`, and `meta/workspaces.json`**

In `brain/workspaces.py`:

```python
def entry_paths(slug: str) -> list:
    """All registered host paths for `slug`, deduplicated while preserving order."""
    info = entry(slug)
    raw = [info.get("path"), *(info.get("paths") or [])]
    seen = []
    for p in raw:
        s = str(p or "").strip()
        if s and s not in seen:
            seen.append(s)
    return seen


def active_path(slug: str) -> str:
    """Return the first registered path for `slug` that exists on this host, or primary `path`."""
    candidates = entry_paths(slug)
    for candidate in candidates:
        if os.path.isdir(candidate):
            return candidate
    return candidates[0] if candidates else ""
```

Update `registered_path_problem(slug)` to iterate `entry_paths(slug)` and return `""` if any candidate `os.path.isdir(c)`, otherwise return `"no path bound"` or `f"path does not exist on this host: {', '.join(candidates)}"`.
Update `_from_path(start)` to check all paths in `entry_paths(slug)`.
Update `register(...)` so when `path` is provided, it preserves existing non-local `paths` in `"paths"` while updating `"path"` to the newly bound path and appending it to `"paths"` if missing.

Update `D:\projects\second-brain\meta\workspaces.json` so `global` and `jarvis` include both the Linux `/mnt/shared/...` path and the existing Windows path:
- `global`: `"path": "D:\\projects\\second-brain"`, `"paths": ["D:\\projects\\second-brain", "/mnt/shared/projects/second-brain"]`
- `jarvis`: `"path": "D:\\projects\\JARVIS\\voice-assistant"`, `"paths": ["D:\\projects\\JARVIS\\voice-assistant", "/mnt/shared/projects/JARVIS/voice-assistant"]`

- [ ] **Step 4: Run test to verify it passes**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_workspaces -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add brain/workspaces.py meta/workspaces.json tests/test_workspaces.py
git commit -m "feat(workspaces): support multi-host paths list in registry and doctor"
```

---

### Task 3: Skill Discovery Drift & Host Config Reconciliation (`brain/agents.py`, `brain setup`)

**Files:**
- Modify: `brain/agents.py:759-774`
- Test: `tests/test_agents.py`
- Host configs updated via `engine.py setup`: `C:\Users\h0093\.gemini\config\skills\second-brain\SKILL.md`, `C:\Users\h0093\.qoder\settings.json`, `C:\Users\h0093\.claude\settings.json`

**Interfaces:**
- Produces: `brain.agents.skill_dirs(project_root: str = "") -> list[Path]` including `HOME / ".gemini" / "config" / "skills" / "second-brain"`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_agents.py`:

```python
    def test_install_skill_updates_gemini_config_skills_dir(self):
        stale = self.write(".gemini/config/skills/second-brain/SKILL.md", "stale v4.1")
        actions = []
        agents.install_skill(actions)
        self.assertEqual(stale.read_text(encoding="utf-8"), agents.skill_body())
        self.assertNotIn("brain_cycle_route", stale.read_text(encoding="utf-8"))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_agents -v`
Expected: FAIL (`'stale v4.1' != agents.skill_body()`).

- [ ] **Step 3: Add `.gemini/config/skills` to `agents.skill_dirs()` and run `brain setup`**

In `brain/agents.py:771-773`:

```python
    dirs += [HOME / ".agents" / "skills", HOME / ".claude" / "skills",
             HOME / ".qoder" / "skills", HOME / ".gemini" / "config" / "skills"]
```

- [ ] **Step 4: Run tests, then run `engine.py setup` and `engine.py doctor`**

Run:
1. `mcp\.venv\Scripts\python.exe -m unittest tests.test_agents -v` -> Expected: PASS
2. `mcp\.venv\Scripts\python.exe engine.py setup` -> Updates `~/.gemini/config/skills/second-brain/SKILL.md`, `~/.qoder/settings.json` (`brain_mcp.py`), and `~/.claude/settings.json` (Windows `if exist` guard command).
3. `mcp\.venv\Scripts\python.exe engine.py doctor` -> Expected: `23/23 checks passed` (all non-advisory checks `OK`).

- [ ] **Step 5: Commit**

```bash
git add brain/agents.py tests/test_agents.py
git commit -m "fix(agents): include ~/.gemini/config/skills in skill_dirs"
```

---

### Task 4: 5-Arm `CircuitBreaker` Core Engine (`brain/breaker.py`, `brain/const.py`)

**Files:**
- Create: `brain/breaker.py`
- Modify: `brain/const.py:364-376` (`DEFAULT_CONFIG["breaker"]`)
- Test: `tests/test_breaker.py`

**Interfaces:**
- Produces:
  - `BreakerConfig` dataclass (`enabled: bool = True`, `hard_stop: bool = False`, `repeated_tool_limit: int = 8`, `error_storm_limit: int = 5`, `token_velocity_per_min: int = 60_000`, `cost_cap_usd: float | None = None`, `agent_token_caps: dict[str, int] = field(default_factory=dict)`)
  - `UsageSample` dataclass (`agent_id: str`, `session_id: str`, `ts_ms: int`, `input_tokens: int = 0`, `output_tokens: int = 0`, `cache_read: int = 0`, `cache_creation: int = 0`, `model: str = ""`, `usd: float = 0.0`)
  - `BreakerInput` dataclass (`agent_id: str`, `sample: UsageSample | None = None`, `progressing: bool = False`, `last_work_ms: int | None = None`, `limit_reason: str = ""`)
  - `CircuitBreaker` class with `record_tool_use(agent_id, tool_name, tool_input, now_ms=None)`, `record_error(agent_id, now_ms=None)`, `record_user_prompt(agent_id, now_ms=None)`, `record_compact_start(agent_id, now_ms=None)`, `record_compact_end(agent_id, now_ms=None)`, `tick(inputs: list[BreakerInput], now_ms: int | None = None) -> list[dict]`, `level_for(agent_id) -> str`, `snapshot() -> dict`, `to_dict() / from_dict(data, cfg)`, `reset(agent_id: str = "")`.
  - `load_breaker(workspace: str, cfg: dict | None = None) -> CircuitBreaker` & `save_breaker(workspace: str, breaker: CircuitBreaker) -> None`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_breaker.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_breaker -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'brain.breaker'`).

- [ ] **Step 3: Implement `brain/breaker.py` and add `DEFAULT_CONFIG["breaker"]` in `brain/const.py`**

Create `brain/breaker.py` implementing all 5 trip arms (`repeat_loop`, `error_storm`, `spend` token/cost/velocity, `no_progress` with `NO_PROGRESS_BEATS = 2`), `COMPACT_GRACE_MS = 300_000`, `POST_COMPACT_GRACE_MS = 90_000`, `STALE_EVIDENCE_MS = 300_000`, `RESEND_COOLDOWN_MS = 600_000`, 1-level-per-beat escalation/recovery, SHA-256 truncated tool-input hashing (`tool_key`), and atomic JSON persistence (`load_breaker` / `save_breaker` at `workspaces/<slug>/logs/.breaker_state.json`).

In `brain/const.py:364-376`, add `"breaker"` to `DEFAULT_CONFIG`:

```python
    "breaker": {
        "enabled": True,
        "hard_stop": False,
        "repeated_tool_limit": 8,
        "error_storm_limit": 5,
        "token_velocity_per_min": 60000,
        "cost_cap_usd": None,
        "agent_token_caps": {},
    },
```

- [ ] **Step 4: Run test to verify it passes**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_breaker -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add brain/breaker.py brain/const.py tests/test_breaker.py
git commit -m "feat(breaker): add 5-arm CircuitBreaker engine"
```

---

### Task 5: Wire `CircuitBreaker` into `daemon.py`, `cli.py`, `http.py`, and `mcp/brain_mcp.py`

**Files:**
- Modify: `brain/daemon.py:78-140,175-231`
- Modify: `brain/cli.py` (update `cmd_guard`, add `cmd_breaker` + parser subcommand)
- Modify: `brain/http.py` (add `GET /api/breaker`, `POST /api/breaker/reset`, include `"breaker"` in `_mission_control_state()`)
- Modify: `mcp/brain_mcp.py` (add `brain_breaker` tool + `_READ_ONLY`/`_DEFAULTS`)
- Test: `tests/test_breaker_integration.py`

**Interfaces:**
- Consumes: `brain.breaker.CircuitBreaker`, `load_breaker`, `save_breaker`, `BreakerInput` (Task 4)
- Produces: `brain guard` tool-use recording & `stopped` refusal; `daemon` live-run breaker tick + steer/constrain note posting + optional `hard_stop` termination; `brain breaker` CLI; `/api/breaker` HTTP endpoints; `brain_breaker` MCP tool.

- [ ] **Step 1: Write the failing test**

Create `tests/test_breaker_integration.py`:

```python
import json
import unittest

import tests.harness as h
from brain import breaker, cli, coordination, daemon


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
            cb.tick([breaker.BreakerInput("codex", progressing=True)], now_ms=1_000_000 + lvl * 1000)
        breaker.save_breaker("global", cb)

        code, out = h.run("breaker", "--workspace", "global", "--json")
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["agents"]["codex"]["level"], "stopped")

        code2, out2 = h.run("guard", "a.py", "--agent", "codex", "--workspace", "global")
        self.assertNotEqual(code2, 0)
        self.assertIn("circuit breaker", out2.lower())

        code3, _ = h.run("breaker", "reset", "--agent", "codex", "--workspace", "global")
        self.assertEqual(code3, 0)
        cb2 = breaker.load_breaker("global", cfg)
        self.assertEqual(cb2.level_for("codex"), "healthy")


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_breaker_integration -v`
Expected: FAIL (`unrecognized arguments: breaker` / no `breaker` subcommand).

- [ ] **Step 3: Wire `CircuitBreaker` into `cli.py`, `daemon.py`, `http.py`, and `mcp/brain_mcp.py`**

- In `brain/cli.py`:
  - In `cmd_guard`: when `agent` is present and breaker is enabled, load workspace breaker; if `breaker.level_for(agent) == "stopped"`, refuse with exit code 1 (`"REFUSED (circuit breaker): agent is stopped; run brain breaker reset"`). Otherwise record the tool use (`tool_name`, `{"file": path}`), persist, and continue normal lease checks.
  - Add `cmd_breaker` (`brain breaker [--workspace W] [--json]`, `brain breaker reset [--agent A]`, `brain breaker record-error --agent A`, `brain breaker record-sample --agent A --input N --output N --usd F`).
- In `brain/daemon.py`:
  - Add `tick_live_runs(workspace: str, cfg: dict | None = None) -> list[dict]` called during `auto_cycle` / `run()` beat: inspect active run records (`pid_alive(pid)`), check `log` file `mtime` + `coordination` activity for `progressing` / `last_work_ms`, load workspace `CircuitBreaker`, run `tick(...)`, save state.
  - On `action in ("steer", "constrain")`: post a workspace note via `coordination.post_note(...)` and emit `BREAKER_STEER` / `BREAKER_CONSTRAIN` via `events.emit(...)`.
  - On `action == "stop"` (only reached when `hard_stop=True`): terminate live PID, close active session, emit `BREAKER_STOP`, and block card.
- In `brain/http.py`:
  - Add `GET /api/breaker` and `POST /api/breaker/reset`, and add `"breaker": breaker.load_breaker(ws, cfg).snapshot()` to `_mission_control_state()`.
- In `mcp/brain_mcp.py`:
  - Add `brain_breaker(action: str = "status", agent: str = "", workspace: str = "") -> str` delegating to `cli.cmd_breaker`.

- [ ] **Step 4: Run test to verify it passes**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_breaker tests.test_breaker_integration tests.test_daemon -v`
Expected: PASS (if `tests.test_daemon` exists; verify exact test module names in `tests/`).

- [ ] **Step 5: Commit**

```bash
git add brain/cli.py brain/daemon.py brain/http.py mcp/brain_mcp.py tests/test_breaker_integration.py
git commit -m "feat(breaker): integrate CircuitBreaker with guard, daemon, HTTP, and MCP"
```

---

### Task 6: Sealed Secrets Store (`brain/sealed_secrets.py`)

**Files:**
- Create: `brain/sealed_secrets.py`
- Test: `tests/test_sealed_secrets.py`

**Interfaces:**
- Consumes: `brain.paths.vault_path()`, `seal_private()`, `atomic_write()`, `read_json()`
- Produces:
  - `SecretUse` validation (`{"kind": "http", "url": base_url}`, `{"kind": "env"}`, `{"kind": "app"}`, `{"kind": "held", "url": base_url}`, `{"kind": "held-env"}`)
  - `base_address(url: str) -> str` (validates `http`/`https`, rejects userinfo, strips trailing slash, normalizes origin + path)
  - `seal_secret(ref: str, use: dict, value: str) -> str` (returns `"s1:" + base64(...)` AES-256-GCM envelope)
  - `open_sealed(ref: str, expected_use: dict) -> str` (raises `PermissionError` / `ValueError` on `held`/`held-env`, mismatched `ref`, mismatched `SecretUse`, or tampered ciphertext)
  - `put_secret(ref: str, use: dict, value: str) -> None`, `release_held(ref: str) -> None`, `delete_secret(ref: str) -> bool`, `list_secrets() -> list[dict]` (metadata only — **never** returns plaintext values).

- [ ] **Step 1: Write the failing test**

Create `tests/test_sealed_secrets.py`:

```python
import unittest

import tests.harness as h
from brain import sealed_secrets as ss


class SealedSecretsTests(unittest.TestCase):
    def setUp(self):
        h.reset_vault()

    def test_seal_open_binds_ref_and_use(self):
        use = {"kind": "http", "url": "https://api.github.com/"}
        ss.put_secret("int:gh", use, "ghp_secret_value")

        val = ss.open_sealed("int:gh", {"kind": "http", "url": "https://api.github.com"})
        self.assertEqual(val, "ghp_secret_value")

        with self.assertRaises(ValueError):
            ss.open_sealed("int:gh", {"kind": "http", "url": "https://evil.example.com"})
        with self.assertRaises(ValueError):
            ss.open_sealed("int:gh", {"kind": "env"})
        with self.assertRaises(KeyError):
            ss.open_sealed("int:other", use)

    def test_held_secret_cannot_be_opened_until_released(self):
        ss.put_secret("int:held", {"kind": "held", "url": "https://api.linear.app"}, "lin_123")
        with self.assertRaises(PermissionError):
            ss.open_sealed("int:held", {"kind": "http", "url": "https://api.linear.app"})

        ss.release_held("int:held")
        self.assertEqual(
            ss.open_sealed("int:held", {"kind": "http", "url": "https://api.linear.app"}),
            "lin_123",
        )

    def test_list_secrets_never_leaks_plaintext(self):
        ss.put_secret("int:tok", {"kind": "env"}, "super-secret-xyz")
        rows = ss.list_secrets()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("super-secret-xyz", str(rows))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_sealed_secrets -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'brain.sealed_secrets'`).

- [ ] **Step 3: Implement `brain/sealed_secrets.py`**

Implement `brain/sealed_secrets.py` using `cryptography.hazmat.primitives.ciphers.aead.AESGCM`:
- Master key at `paths.vault_path() / ".trust" / "secrets.key"` (32 random bytes via `os.urandom(32)`, persisted atomically and sealed via `paths.seal_private()`).
- Sealed store at `paths.vault_path() / ".trust" / "secrets.json"` (sealed via `paths.seal_private()`).
- Envelope format: `"s1:" + base64.b64encode(b"\x01" + nonce_12b + ciphertext_with_tag)` encrypting UTF-8 JSON `{"r": ref, "u": clean_use(use), "v": value}` with AAD `ref.encode("utf-8")`.
- Enforce `MAX_SECRET_CHARS = 65536`.

- [ ] **Step 4: Run test to verify it passes**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_sealed_secrets -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add brain/sealed_secrets.py tests/test_sealed_secrets.py
git commit -m "feat(secrets): add AES-256-GCM sealed secret store bound to SecretUse"
```

---

### Task 7: Loopback Capability Broker & Worker Provisioning (`brain/broker.py`, `brain/dispatch.py`, `brain/http.py`, `brain/cli.py`)

**Files:**
- Create: `brain/broker.py`
- Modify: `brain/dispatch.py:450-530` (grant per-dispatch broker token, inject `BRAIN_BROKER_URL` / `BRAIN_BROKER_TOKEN`, revoke on finish)
- Modify: `brain/http.py` (optional broker startup in `serve()` + write-only `/api/integrations` & `/api/secrets` management endpoints)
- Modify: `brain/cli.py` (add `cmd_secret` and `cmd_integration` subcommands)
- Test: `tests/test_broker.py`

**Interfaces:**
- Consumes: `brain.sealed_secrets` (`put_secret`, `open_sealed`, `release_held`, `delete_secret`, `list_secrets`, `base_address`) (Task 6)
- Produces:
  - `IntegrationBroker` class (`start()`, `stop()`, `url`, `grant(worker_id, allowed_ids) -> str`, `revoke(worker_id) -> None`)
  - `resolve_upstream_url(base_url: str, rel_path: str) -> str`
  - `register_integration(integration_id: str, base_url: str, auth_mode: str = "bearer", header_name: str = "", query_param: str = "", secret_value: str = "", enabled: bool = True) -> dict` (stores config in `meta/integrations.json` and secret in `sealed_secrets` under `int:<id>`).

- [ ] **Step 1: Write the failing test**

Create `tests/test_broker.py`:

```python
import http.server
import threading
import unittest
import urllib.error
import urllib.request

import tests.harness as h
from brain import broker


class _EchoHandler(http.server.BaseHTTPRequestHandler):
    seen_headers = {}
    seen_path = ""

    def do_GET(self):
        type(self).seen_headers = {k.lower(): v for k, v in self.headers.items()}
        type(self).seen_path = self.path
        self.send_response(200)
        self.send_header("Set-Cookie", "upstream=leak")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, *_args):
        pass


class BrokerTests(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EchoHandler)
        self.up_thread = threading.Thread(target=self.upstream.serve_forever, daemon=True)
        self.up_thread.start()
        up_url = f"http://127.0.0.1:{self.upstream.server_address[1]}/v1"
        broker.register_integration("echo", base_url=up_url, auth_mode="bearer", secret_value="real-api-key-999")
        self.brk = broker.IntegrationBroker()
        self.brk.start()

    def tearDown(self):
        self.brk.stop()
        self.upstream.shutdown()
        self.upstream.server_close()

    def test_capability_token_proxies_injects_auth_and_strips_cookies(self):
        tok = self.brk.grant("worker-1", ["echo"])
        req = urllib.request.Request(
            f"{self.brk.url}/i/echo/items?x=1",
            headers={"Authorization": f"Bearer {tok}", "Cookie": "bad=1"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIsNone(resp.headers.get("Set-Cookie"))
        self.assertEqual(body, '{"ok":true}')
        self.assertEqual(_EchoHandler.seen_path, "/v1/items?x=1")
        self.assertEqual(_EchoHandler.seen_headers.get("authorization"), "Bearer real-api-key-999")
        self.assertNotIn("cookie", _EchoHandler.seen_headers)

    def test_blocks_traversal_and_ungranted_integration(self):
        tok = self.brk.grant("worker-1", ["other"])
        for bad_url in (
            f"{self.brk.url}/i/echo/items",
            f"{self.brk.url}/i/echo/..%2Fetc%2Fpasswd",
        ):
            req = urllib.request.Request(bad_url, headers={"X-Brain-Broker-Token": tok})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertIn(ctx.exception.code, (400, 403))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_broker -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'brain.broker'`).

- [ ] **Step 3: Implement `brain/broker.py` and integrate with `dispatch.py`, `http.py`, and `cli.py`**

Implement `brain/broker.py`:
- Registry at `paths.meta_path() / "integrations.json"` (never stores secrets, only `id`, `base_url`, `auth_mode` in `("none", "bearer", "header", "prefix", "query", "basic")`, `header_name`, `query_param`, `enabled`, `secret_ref`).
- `resolve_upstream_url(base_url, rel_path)`: decodes URL path, blocks `scheme://`, `//`, and `..` segments, joins strictly under `base_url`, verifies `parsed.netloc == base.netloc` and `parsed.path.startswith(base.path)`.
- `IntegrationBroker` running `ThreadingHTTPServer(("127.0.0.1", 0), ...)`:
  - `GET /i` -> allowed enabled integration IDs.
  - `<METHOD> /i/<integration_id>/<path...>` -> verifies token with `hmac.compare_digest`, checks `integration_id in allowed_ids`, opens `sealed_secrets.open_sealed(secret_ref, {"kind": "http", "url": base_url})`, strips `authorization`, `x-brain-broker-token`, `host`, `cookie`, `content-length`, and hop-by-hop headers, injects auth header/query, caps body at `10 * 1024 * 1024` bytes, uses a custom `urllib.request.HTTPRedirectHandler` raising on 3xx (disabling redirects), `timeout=30`, and strips `set-cookie`, `content-encoding`, `content-length`, and hop-by-hop headers from response.
- Wire into `brain/http.py` (`serve()` optionally starts `IntegrationBroker` and attaches it to server, exposing `POST /api/integrations` and `GET /api/integrations` without secrets), `brain/dispatch.py` (when a running broker is attached or `integrations.json` has enabled entries and task/agent specifies integrations, pass `BRAIN_BROKER_URL` and `BRAIN_BROKER_TOKEN` in child env and revoke on completion), and `brain/cli.py` (`brain secret set|list|release|delete`, `brain integration add|list|remove`).

- [ ] **Step 4: Run test to verify it passes**

Run: `mcp\.venv\Scripts\python.exe -m unittest tests.test_broker tests.test_sealed_secrets -v`
Expected: PASS

- [ ] **Step 5: Full verification & Doctor check**

Run:
1. `mcp\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"`
2. `mcp\.venv\Scripts\python.exe engine.py doctor`
Expected: Full test suite passes and `engine.py doctor` passes `23/23 checks passed`.
