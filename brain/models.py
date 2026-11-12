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

# In-memory cache for live query results
_MODEL_CACHE: Dict[str, List[dict]] = {}


def query_live_models(agent: str) -> List[dict]:
    """Query an agent CLI live for its available models."""
    canonical = board.resolve_agent(agent)
    if canonical in _MODEL_CACHE:
        return _MODEL_CACHE[canonical]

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
        models = list(FALLBACK_MODELS.get(canonical, []))

    _MODEL_CACHE[canonical] = models
    return models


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


