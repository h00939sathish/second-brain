# -*- coding: utf-8 -*-
"""Model discovery and intelligent model selection for Second Brain agents.

Allows agents and dispatchers to:
1. Discover which AI models are available for each agent CLI on this machine.
2. Intelligently recommend or choose the optimal model based on task complexity,
   agent role, and technical domain.
3. Automatically format CLI invocation flags (--model / -m) during dispatch.
"""

import json
import re
import shutil
import subprocess
import time
from typing import Dict, List, Optional

from . import board, const
from .errors import BrainError

# Honest labelling: this table is a hint frozen in code, not live discovery.
# Verify against the seat's own CLI (`codex debug models`, `opencode models`)
# before picking a --model from it.
STATIC_MODELS_UPDATED = "2026-11-06"

# Static fallback registries when a CLI cannot be queried live
FALLBACK_MODELS = {
    "agy": [
        {"id": "gemini-3.8-flash-high", "name": "Gemini 3.8 Flash (High)", "tier": "balanced"},
        {"id": "gemini-3.8-flash-medium", "name": "Gemini 3.8 Flash (Medium)", "tier": "balanced"},
        {"id": "gemini-3.8-flash-low", "name": "Gemini 3.8 Flash (Low)", "tier": "fast"},
        {"id": "gemini-3.1-pro-high", "name": "Gemini 3.1 Pro (High)", "tier": "reasoning"},
        {"id": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6 (Thinking)", "tier": "balanced"},
        {"id": "claude-opus-4-6-thinking", "name": "Claude Opus 4.6 (Thinking)", "tier": "reasoning"},
        {"id": "gpt-oss-120b-medium", "name": "GPT-OSS 120B (Medium)", "tier": "balanced"},
    ],
    "opencode": [
        {"id": "opencode/big-pickle", "name": "Big Pickle (High Reasoning)", "tier": "reasoning"},
        {"id": "opencode/deepseek-v4.1-flash-free", "name": "DeepSeek v4.1 Flash (Free)", "tier": "balanced"},
        {"id": "opencode/nemotron-3.5-lightning-free", "name": "Nemotron 3.5 Lightning (Free)", "tier": "balanced"},
        {"id": "opencode/mimo-v2.6-flash-free", "name": "Mimo v2.6 Flash (Free)", "tier": "fast"},
        {"id": "opencode/ling-3.0-flash-fin-free", "name": "Ling 3.0 Flash (Free)", "tier": "fast"},
        {"id": "opencode/nemotron-3-ultra-free", "name": "Nemotron 3 Ultra (Free)", "tier": "reasoning"},
    ],
    "claude": [
        {"id": "sonnet", "name": "Claude 3.7 / 3.5 Sonnet", "tier": "balanced"},
        {"id": "opus", "name": "Claude Opus (High Reasoning)", "tier": "reasoning"},
        {"id": "haiku", "name": "Claude Haiku (Fast)", "tier": "fast"},
    ],
    "codex": [
        # From `codex debug models` on this account (measured 2026-11-05); the
        # former o3/gpt-4o/o4-mini ids were all refused with 400 model_not_found.
        {"id": "gpt-5.6-terra", "name": "GPT-5.6 Terra", "tier": "reasoning"},
        {"id": "gpt-5.6-luna", "name": "GPT-5.6 Luna", "tier": "balanced"},
        {"id": "gpt-reserve", "name": "GPT Reserve", "tier": "balanced"},
        {"id": "codex-auto-review", "name": "Codex Auto Review", "tier": "fast"},
    ],
    "crush": [
        {"id": "openai/o3", "name": "OpenAI o3", "tier": "reasoning"},
        {"id": "openai/gpt-4o", "name": "OpenAI GPT-4o", "tier": "balanced"},
        {"id": "openai/gpt-4o-mini", "name": "OpenAI GPT-4o Mini", "tier": "fast"},
        {"id": "anthropic/claude-sonnet-4-6", "name": "Claude Sonnet 4.6", "tier": "balanced"},
        {"id": "anthropic/claude-opus-4-6", "name": "Claude Opus 4.6", "tier": "reasoning"},
    ],
    "freebuff": [
        {"id": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6", "tier": "balanced"},
        {"id": "gpt-4o", "name": "GPT-4o", "tier": "balanced"},
    ],
    "hermes": [
        {"id": "hermes-pro", "name": "Hermes Pro Orchestrator", "tier": "reasoning"},
        {"id": "hermes-flash", "name": "Hermes Flash", "tier": "fast"},
    ],
    "gemini": [
        {"id": "gemini-2.5-pro", "name": "Gemini 2.5 Pro", "tier": "reasoning"},
        {"id": "gemini-2.5-flash", "name": "Gemini 2.5 Flash", "tier": "fast"},
    ],
}

# Live probe results are cached for this long. A dispatch loop must never pay a
# CLI probe twice: the first call blocks up to the per-CLI timeout, the rest are
# dict lookups. `_MODEL_CACHE.clear()` drops everything (tests invalidate with it).
MODEL_CACHE_TTL_SECONDS = 300.0

# canonical -> {"models": [...], "live": bool, "at": time.monotonic()}
_MODEL_CACHE: Dict[str, dict] = {}


def query_live_models(agent: str) -> List[dict]:
    """Query an agent CLI live for its available models (static hint if offline).

    Cached for MODEL_CACHE_TTL_SECONDS; the returned rows are a copy, so a caller
    that mutates the list cannot poison the cache.
    """
    canonical = board.resolve_agent(agent)
    cached = _MODEL_CACHE.get(canonical)
    if cached and time.monotonic() - cached["at"] < MODEL_CACHE_TTL_SECONDS:
        return list(cached["models"])

    models, live = _probe_models(canonical)
    _MODEL_CACHE[canonical] = {"models": models, "live": live, "at": time.monotonic()}
    return list(models)


def _probe_models(canonical: str):
    """Probe one seat's CLI. Returns (models, live); `live` is False when the rows
    are the frozen hint rather than what this machine actually reports."""
    models: List[dict] = []

    if canonical == "agy" and shutil.which("agy"):
        try:
            res = subprocess.run(["agy", "models"], capture_output=True, text=True, timeout=8)
            for line in res.stdout.splitlines():
                line = re.sub(r'[\u2800-\u28ff]', '', line).strip()
                parts = line.split(None, 1)
                if len(parts) >= 1 and parts[0]:
                    mid = parts[0]
                    name = parts[1] if len(parts) > 1 else mid
                    tier = "reasoning" if any(w in mid for w in ("pro", "opus", "thinking")) else ("fast" if "low" in mid else "balanced")
                    models.append({"id": mid, "name": name, "tier": tier})
        except Exception:
            pass

    elif canonical == "opencode" and shutil.which("opencode"):
        try:
            res = subprocess.run(["opencode", "models"], capture_output=True, text=True, timeout=8)
            for line in res.stdout.splitlines():
                line = line.strip()
                if line and not line.startswith("="):
                    tier = "reasoning" if any(w in line for w in ("pickle", "ultra")) else ("fast" if "flash" in line else "balanced")
                    models.append({"id": line, "name": line, "tier": tier})
        except Exception:
            pass

    elif canonical == "crush" and shutil.which("crush"):
        try:
            res = subprocess.run(["crush", "models"], capture_output=True, text=True, timeout=8)
            for line in res.stdout.splitlines():
                clean = re.sub(r'[│├──└──\s]', '', line)
                if "/" in clean and "(" not in clean:
                    tier = "reasoning" if any(w in clean for w in ("o3", "o1", "opus", "pro")) else ("fast" if any(w in clean for w in ("mini", "nano", "flash")) else "balanced")
                    models.append({"id": clean, "name": clean, "tier": tier})
                    if len(models) >= 30:
                        break
        except Exception:
            pass

    if not models:
        return list(FALLBACK_MODELS.get(canonical, [])), False
    return models, True


def live_models(agent: str) -> List[dict]:
    """Only the rows the seat's own CLI reported; empty when all we have is the hint.

    Model pinning hangs off this: an id nobody verified is worse than the seat's
    own default, so a fallback-only answer must not become a `--model` flag.
    """
    canonical = board.resolve_agent(agent)
    query_live_models(canonical)
    entry = _MODEL_CACHE.get(canonical) or {}
    return list(entry.get("models") or []) if entry.get("live") else []


def list_all_models(agent: str = "") -> dict:
    """Return dictionary of agent -> list of available models."""
    if agent:
        canonical = board.resolve_agent(agent)
        return {canonical: query_live_models(canonical)}

    all_agents = ["agy", "claude", "codex", "opencode", "crush", "gemini", "freebuff", "hermes"]
    result = {}
    for ag in all_agents:
        result[ag] = query_live_models(ag)
    return result


def recommend_model(agent: str, prompt: str = "", role: str = "", files: list = None) -> dict:
    """Recommend the optimal model for an agent based on task requirements.

    Rules:
    - Planning, architectural refactors, and complex audit -> 'reasoning' tier (e.g. o3, opus, pro)
    - Standard feature building and multi-file changes -> 'balanced' tier (e.g. sonnet, flash-high, gpt-4o)
    - Minor fixes, typos, quick review, trivial tests -> 'fast' tier (e.g. flash-low, haiku, mimo)
    """
    canonical = board.resolve_agent(agent) or "agy"
    available = query_live_models(canonical)
    if not available:
        available = FALLBACK_MODELS.get(canonical, [{"id": "default", "name": "Default", "tier": "balanced"}])

    # Assess complexity
    is_complex, score, signals = board.complexity(prompt)
    role_norm = (role or board.role_of(canonical)).lower()

    prompt_l = prompt.lower()
    if role_norm in ("planner", "orchestrator", "lead") or score >= 4 or any(w in prompt_l for w in ("architect", "audit", "invariant", "protocol")):
        target_tier = "reasoning"
        reason = f"High-reasoning model recommended for {role_norm} role (complexity score: {score})"
    elif role_norm in ("qa", "triage") or (score == 0 and not is_complex and any(w in prompt_l for w in ("typo", "formatting", "minor", "comment", "docstring"))):
        target_tier = "fast"
        reason = f"Fast lightweight model recommended for minor {role_norm} task"
    elif is_complex or role_norm in ("builder", "reviewer") or (files and len(files) > 1):
        target_tier = "balanced"
        reason = f"Balanced coding model recommended for {role_norm} task (complexity score: {score})"
    else:
        target_tier = "fast"
        reason = f"Fast lightweight model recommended for direct {role_norm} task"

    # Select candidate matching target_tier
    matching = [m for m in available if m.get("tier") == target_tier]
    if not matching and target_tier == "reasoning":
        matching = [m for m in available if m.get("tier") == "balanced"]
    if not matching:
        matching = available

    chosen = matching[0]

    return {
        "agent": canonical,
        "model_id": chosen["id"],
        "model_name": chosen.get("name", chosen["id"]),
        "tier": target_tier,
        "reason": reason,
        "flag": format_model_flag(canonical, chosen["id"]),
    }


def format_model_flag(agent: str, model_id: str) -> list[str]:
    """Return the exact CLI arguments to pass this model to the agent."""
    canonical = board.resolve_agent(agent)
    if not model_id or model_id == "default":
        return []

    if canonical in ("codex", "opencode", "crush", "gemini", "hermes"):
        return ["-m", model_id]
    elif canonical in ("agy", "claude"):
        return ["--model", model_id]
    return ["--model", model_id]


def format_effort_flag(agent: str, effort: str) -> list[str]:
    """The CLI arguments that carry a reasoning effort, if this harness has any.

    Codex is the only seat here with the knob: `-c model_reasoning_effort="high"`
    rides along after `exec -` without disturbing the prompt-on-stdin shape.
    """
    canonical = board.resolve_agent(agent)
    level = str(effort or "").strip().lower()
    if canonical == "codex" and level in const.REASONING_EFFORTS:
        return ["-c", f'model_reasoning_effort="{level}"']
    return []


# ---- dynamic per-dispatch profile (spec-20261214-68fa3f phase 1) ----------
_DOC_EXTENSIONS = (".md", ".txt", ".json", ".toml", ".yaml", ".yml")
_DOC_PREFIXES = ("tests/", "docs/")
_COMPLEX_WORDS = ("security", "auth", "trust", "concurrency", "architecture", "invariant")
_EFFORT_TIERS = {"low": "fast", "medium": "balanced", "high": "reasoning", "xhigh": "reasoning"}


def _files_of(task_fm: dict | None) -> List[str]:
    """Card `files` as a list, whichever way the frontmatter wrote it."""
    raw = (task_fm or {}).get("files")
    if isinstance(raw, (list, tuple)):
        return [str(f).strip() for f in raw if str(f).strip()]
    return [f.strip() for f in str(raw or "").split(",") if f.strip()]


def classify_task_effort(task_fm: dict | None, role: str = "builder") -> str:
    """Reasoning effort for one card.

    Explicit frontmatter wins; otherwise the shape of the work decides: trust or
    multi-file work gets high (xhigh for the orchestrator, who has to hold the
    whole disagreement), a single doc/test/config gets low, everything else medium.
    """
    fm = task_fm or {}
    explicit = str(fm.get("effort") or "").strip().lower()
    if explicit in const.REASONING_EFFORTS:
        return explicit

    files = [f.replace("\\", "/").lstrip("./") for f in _files_of(fm)]
    sensitive = any(path == sp or path.endswith("/" + sp)
                    for path in files for sp in const.SECURITY_SENSITIVE_PATHS)
    labeled = " ".join(str(fm.get(k) or "") for k in ("phase", "tags")).lower()
    tagged = any(word in labeled for word in _COMPLEX_WORDS)
    if sensitive or len(files) >= 4 or tagged:
        return "xhigh" if role == "orchestrator" else "high"
    if len(files) == 1:
        only = files[0]
        if only.startswith(_DOC_PREFIXES) or only.endswith(_DOC_EXTENSIONS):
            return "low"
    return "medium"


def _pick_model(pool: List[dict], effort: str) -> str:
    """The best row of `pool` for this effort, degrading instead of returning ""."""
    for tier in (_EFFORT_TIERS.get(effort, "balanced"), "balanced", "reasoning", "fast"):
        for row in pool:
            if row.get("tier") == tier and row.get("id"):
                return str(row["id"])
    return str(pool[0].get("id") or "") if pool else ""


def resolve_dispatch_profile(agent: str, role: str = "builder", task_fm: dict | None = None,
                             explicit_model: str = "", explicit_effort: str = "") -> dict:
    """Model, reasoning effort, and where each came from, for one dispatch.

    Precedence: explicit flag -> card frontmatter -> live catalogue -> the
    harness's own default (`model=""`, no flag at all). Only a seat whose CLI
    exposes a model list gets a pinned model, so an unverified fallback id never
    becomes a `--model` nobody can undo.
    """
    canonical = board.resolve_agent(agent) or "opencode"
    role = role or "builder"
    effort = str(explicit_effort or "").strip().lower()
    if effort not in const.REASONING_EFFORTS:
        effort = classify_task_effort(task_fm, role=role)

    for source, model in (("explicit", str(explicit_model or "").strip()),
                          ("task", str((task_fm or {}).get("model") or "").strip())):
        if model:
            return {"agent": canonical, "model": model, "effort": effort, "source": source}

    live = live_models(canonical)
    if live:
        chosen, source = _pick_model(live, effort), "live"
    elif canonical == "opencode":
        # opencode has no usable default of its own: dispatch must name a model
        # or the run lands on whatever the CLI picks that week.
        chosen, source = _pick_model(FALLBACK_MODELS["opencode"], effort), "fallback"
    else:
        chosen, source = "", "harness-default"
    return {"agent": canonical, "model": chosen, "effort": effort, "source": source}


# ============================================================================
# Executor & Provider Capability Matrix (spec-20261112-1f8063 / Task 1)
# ============================================================================

EXECUTOR_CAPABILITY_PROFILES = {
    "local_process": {
        "supports_streaming_logs": True,
        "supports_pty_terminal": False,  # On Windows, standard subprocess PTY is not supported natively
        "supports_browser_verification": True,
        "supports_diff_inspection": True,
        "supports_filesystem_lease": True,
        "supports_attestation": True,
        "supports_cancellation": True,
        "auth_mode": "local_process",
        "available": True,
        "unavailable_reason": "",
    },
    "witness_service": {
        "supports_streaming_logs": False,
        "supports_pty_terminal": False,
        "supports_browser_verification": False,
        "supports_diff_inspection": False,
        "supports_filesystem_lease": True,
        "supports_attestation": True,
        "supports_cancellation": False,
        "auth_mode": "named_pipe",
        "available": True,
        "unavailable_reason": "",
    },
    "http_surface": {
        "supports_streaming_logs": True,
        "supports_pty_terminal": False,
        "supports_browser_verification": False,
        "supports_diff_inspection": True,
        "supports_filesystem_lease": True,
        "supports_attestation": True,
        "supports_cancellation": True,
        "auth_mode": "http_bearer",
        "available": True,
        "unavailable_reason": "",
    },
    "mcp_surface": {
        "supports_streaming_logs": False,
        "supports_pty_terminal": False,
        "supports_browser_verification": False,
        "supports_diff_inspection": True,
        "supports_filesystem_lease": True,
        "supports_attestation": True,
        "supports_cancellation": False,
        "auth_mode": "mcp_stdio",
        "available": True,
        "unavailable_reason": "",
    },
}


def get_executor_capabilities(executor_name: str) -> dict:
    """Retrieve capability advertisement for a provider/executor adapter.

    Returns normalized capability dictionary. Unsupported / unavailable states
    are represented explicitly.
    """
    key = (executor_name or "local_process").strip().lower()
    if key in EXECUTOR_CAPABILITY_PROFILES:
        prof = dict(EXECUTOR_CAPABILITY_PROFILES[key])
        # Dynamic capability check for witness service
        if key == "witness_service":
            from . import attest
            if not attest.installed():
                prof["available"] = False
                prof["unavailable_reason"] = "Witness trust anchor not installed in system directory"
        return prof

    return {
        "supports_streaming_logs": False,
        "supports_pty_terminal": False,
        "supports_browser_verification": False,
        "supports_diff_inspection": False,
        "supports_filesystem_lease": False,
        "supports_attestation": False,
        "supports_cancellation": False,
        "auth_mode": "unrecognized",
        "available": False,
        "unavailable_reason": f"Unknown executor/adapter profile {executor_name!r}",
    }


class ExecutorAdapter:
    """Shared adapter boundary for executor identity, capabilities, workspace, commands, artifacts, events, and failure modes."""

    def __init__(self, name: str, workspace: str = ""):
        self.name = (name or "local_process").strip().lower()
        self.workspace = workspace
        self.capabilities = get_executor_capabilities(self.name)
        self.failure_modes = [
            "timeout",
            "exit_non_zero",
            "lease_conflict",
            "unauthorized",
            "process_boundary_error",
        ]
        self.commands = ["status", "capabilities", "inspect"]

    def describe(self) -> dict:
        return {
            "name": self.name,
            "workspace": self.workspace,
            "available": self.capabilities.get("available", False),
            "unavailable_reason": self.capabilities.get("unavailable_reason", ""),
            "capabilities": dict(self.capabilities),
            "failure_modes": list(self.failure_modes),
            "commands": list(self.commands),
        }

    def inspect_state(self, task_id: str = "") -> dict:
        from .paths import now
        return {
            "name": self.name,
            "task_id": task_id,
            "workspace": self.workspace,
            "available": self.capabilities.get("available", False),
            "unavailable_reason": self.capabilities.get("unavailable_reason", ""),
            "freshness": now(),
            "provenance": "canonical_engine",
        }


class LocalCliExecutor(ExecutorAdapter):
    """Real local CLI executor adapter representation end-to-end (spec-20261112-1f8063 / Task 3)."""

    def __init__(self, agent_name: str = "opencode", workspace: str = ""):
        super().__init__(name="local_process", workspace=workspace)
        self.agent_name = board.resolve_agent(agent_name) or "opencode"
        self.commands = ["run", "status", "cancel", "capabilities", "inspect"]

    def describe(self) -> dict:
        from . import agents
        info = super().describe()
        info["agent"] = self.agent_name
        cli_bin = agents.find_cli(self.agent_name)
        info["cli_installed"] = bool(cli_bin)
        info["cli_path"] = cli_bin or ""
        if not cli_bin:
            info["available"] = False
            info["unavailable_reason"] = f"{self.agent_name} CLI binary not found on host PATH"
        return info

    def inspect_state(self, task_id: str = "") -> dict:
        from . import coordination, dispatch
        from .paths import now
        run = dispatch.read_run_record(self.workspace, task_id) if (self.workspace and task_id) else None
        sessions = [
            s for s in coordination.list_sessions(self.workspace, active_only=True)
            if not task_id or str(s["fm"].get("task_id")) == task_id
        ]
        active_for_agent = [s for s in sessions if s.get("agent") == self.agent_name or s.get("fm", {}).get("agent") == self.agent_name]
        return {
            "name": self.name,
            "agent": self.agent_name,
            "task_id": task_id,
            "workspace": self.workspace,
            "has_active_session": bool(active_for_agent),
            "session_id": active_for_agent[0]["id"] if active_for_agent else None,
            "run_record": run,
            "available": self.capabilities.get("available", False),
            "unavailable_reason": self.capabilities.get("unavailable_reason", ""),
            "freshness": now(),
            "provenance": "canonical_engine",
        }


def get_executor_adapter(name: str = "local_process", workspace: str = "", agent: str = "") -> ExecutorAdapter:
    """Factory returning the appropriate ExecutorAdapter instance."""
    clean = (name or "local_process").strip().lower()
    if clean in ("local_process", "cli", "agent"):
        return LocalCliExecutor(agent_name=agent or "opencode", workspace=workspace)
    return ExecutorAdapter(name=clean, workspace=workspace)


