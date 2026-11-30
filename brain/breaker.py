# -*- coding: utf-8 -*-
"""Stateful 5-arm circuit breaker for agent runs.

Five independent trip arms watch one agent run each:

  repeat_loop   the same tool call, with the same input, over and over
  error_storm   a burst of tool/command failures
  spend         token velocity, per-agent token caps, and the workspace cost cap
  no_progress   beats with no evidence of work (debounced, compaction-aware)
  limit         an explicit upstream limit reason reported by the caller

The breaker only ever moves **one level per beat** (`healthy -> steering ->
constrained -> stopped`) and recovers one level per beat once its evidence is
older than `STALE_EVIDENCE_MS`. `steered` is a request, `constrained` narrows the
agent's options, and `stopped` is only reachable with `hard_stop`, because
killing a run is a human decision.

Persistence is per workspace at `workspaces/<slug>/logs/.breaker_state.json`.
"""

import json
import time
from dataclasses import dataclass, field, fields
from hashlib import sha256
from pathlib import Path

from . import const, paths

LEVELS = ("healthy", "steering", "constrained", "stopped")
COMPACT_GRACE_MS = 300_000
POST_COMPACT_GRACE_MS = 90_000
STALE_EVIDENCE_MS = 300_000
RESEND_COOLDOWN_MS = 600_000
VELOCITY_WINDOW_MS = 60_000
NO_PROGRESS_BEATS = 2
MAX_TOOL_KEYS = 50
MAX_SAMPLES = 240


@dataclass
class BreakerConfig:
    enabled: bool = True
    hard_stop: bool = False
    repeated_tool_limit: int = 8
    error_storm_limit: int = 5
    token_velocity_per_min: int = 60_000
    cost_cap_usd: float | None = None
    agent_token_caps: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data) -> "BreakerConfig":
        known = {f.name for f in fields(cls)}
        if not isinstance(data, dict):
            return cls()
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class UsageSample:
    agent_id: str
    session_id: str
    ts_ms: int
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_creation: int = 0
    model: str = ""
    usd: float = 0.0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass
class BreakerInput:
    agent_id: str
    sample: UsageSample | None = None
    progressing: bool = False
    last_work_ms: int | None = None
    limit_reason: str = ""


def tool_key(tool_name: str, tool_input) -> str:
    """Stable short hash of one tool call, so repeats are cheap to compare."""
    try:
        payload = json.dumps(tool_input, sort_keys=True, default=str)
    except (TypeError, ValueError):
        payload = repr(tool_input)
    return sha256(f"{tool_name}\x00{payload}".encode("utf-8")).hexdigest()[:16]


def _now_ms() -> int:
    return int(time.time() * 1000)


def breaker_path(workspace: str) -> Path:
    return paths.workspaces_root() / workspace / "logs" / ".breaker_state.json"


def _breaker_cfg(cfg) -> BreakerConfig:
    if cfg is None:
        return BreakerConfig.from_dict(const.DEFAULT_CONFIG.get("breaker"))
    if "breaker" in cfg:
        return BreakerConfig.from_dict(cfg.get("breaker"))
    return BreakerConfig.from_dict(cfg)


def _new_state() -> dict:
    return {
        "level": "healthy",
        "cause": "",
        "last_evidence_ms": 0,
        "trips": 0,
        "no_progress_beats": 0,
        "compact_until": 0,
        "post_compact_until": 0,
        "tool_keys": [],
        "errors": [],
        "samples": [],
    }


class CircuitBreaker:
    def __init__(self, cfg: BreakerConfig | None = None):
        self.cfg = cfg or BreakerConfig()
        self.agents: dict = {}

    # ---- recording -------------------------------------------------------

    def _state(self, agent_id: str) -> dict:
        state = self.agents.get(agent_id)
        if state is None:
            state = self.agents[agent_id] = _new_state()
        return state

    def record_tool_use(self, agent_id: str, tool_name: str, tool_input,
                        now_ms: int | None = None) -> None:
        state = self._state(agent_id)
        state["tool_keys"].append([tool_key(tool_name, tool_input), now_ms or _now_ms()])
        del state["tool_keys"][:-MAX_TOOL_KEYS]

    def record_error(self, agent_id: str, now_ms: int | None = None) -> None:
        state = self._state(agent_id)
        state["errors"].append(now_ms or _now_ms())
        del state["errors"][:-MAX_TOOL_KEYS]

    def record_user_prompt(self, agent_id: str, now_ms: int | None = None) -> None:
        """A new instruction is new intent: stop counting repeats and stalls."""
        state = self._state(agent_id)
        state["tool_keys"] = []
        state["no_progress_beats"] = 0

    def record_compact_start(self, agent_id: str, now_ms: int | None = None) -> None:
        state = self._state(agent_id)
        state["compact_until"] = (now_ms or _now_ms()) + COMPACT_GRACE_MS

    def record_compact_end(self, agent_id: str, now_ms: int | None = None) -> None:
        state = self._state(agent_id)
        state["compact_until"] = 0
        state["post_compact_until"] = (now_ms or _now_ms()) + POST_COMPACT_GRACE_MS

    # ---- evaluation ------------------------------------------------------

    def _in_grace(self, state: dict, now: int) -> bool:
        return now < state.get("compact_until", 0) or now < state.get("post_compact_until", 0)

    def _repeat_loop(self, state: dict) -> bool:
        keys = [entry[0] for entry in state.get("tool_keys", [])]
        limit = max(1, int(self.cfg.repeated_tool_limit))
        if len(keys) < limit:
            return False
        return len(set(keys[-limit:])) == 1

    def _window_samples(self, state: dict, now: int) -> list:
        return [s for s in state.get("samples", []) if now - int(s.get("ts_ms", 0)) <= VELOCITY_WINDOW_MS]

    def _agent_spend(self, state: dict, now: int) -> float:
        return sum(float(s.get("usd", 0.0)) for s in self._window_samples(state, now))

    def _agent_tokens(self, state: dict, now: int) -> int:
        return sum(int(s.get("input_tokens", 0)) + int(s.get("output_tokens", 0))
                   for s in self._window_samples(state, now))

    def _cap(self) -> str:
        return "stopped" if self.cfg.hard_stop else "constrained"

    def _escalate(self, state: dict, cause: str, now: int) -> str:
        level = state.get("level", "healthy")
        index = LEVELS.index(level)
        ceiling = LEVELS.index(self._cap())
        if index < ceiling:
            index += 1
        state["level"] = LEVELS[index]
        state["cause"] = cause
        state["last_evidence_ms"] = now
        state["trips"] = int(state.get("trips", 0)) + 1
        return state["level"]

    def _recover(self, state: dict, now: int) -> str:
        index = LEVELS.index(state.get("level", "healthy"))
        if index > 0:
            index -= 1
        state["level"] = LEVELS[index]
        if index == 0:
            state["cause"] = ""
        state["last_evidence_ms"] = now
        return state["level"]

    def _action_for(self, level: str) -> str:
        return {"steering": "steer", "constrained": "constrain", "stopped": "stop"}.get(level, "none")

    def tick(self, inputs: list, now_ms: int | None = None) -> list:
        now = now_ms or _now_ms()
        decisions = []
        if not self.cfg.enabled:
            return [{"state": {"agent_id": i.agent_id, "level": "healthy", "cause": ""},
                     "action": "none", "reason": "breaker disabled"} for i in inputs]

        for item in inputs:
            state = self._state(item.agent_id)
            if item.sample is not None:
                sample = item.sample
                state["samples"].append({
                    "ts_ms": int(sample.ts_ms or now),
                    "input_tokens": int(sample.input_tokens),
                    "output_tokens": int(sample.output_tokens),
                    "usd": float(sample.usd),
                    "model": sample.model,
                })
                del state["samples"][:-MAX_SAMPLES]

        workspace_spend = sum(self._agent_spend(self._state(i.agent_id), now) for i in inputs)
        top_spender = ""
        if workspace_spend > 0:
            top_spender = max(inputs, key=lambda i: self._agent_spend(self._state(i.agent_id), now)).agent_id

        decisions = []
        for item in inputs:
            state = self._state(item.agent_id)
            now = now_ms or now
            cause = ""
            reason = ""
            if self._repeat_loop(state):
                cause, reason = "repeat_loop", "identical tool call repeated"
            elif len(state.get("errors", [])) >= max(1, int(self.cfg.error_storm_limit)):
                cause, reason = "error_storm", "errors are piling up"
            elif item.limit_reason:
                cause, reason = "limit", item.limit_reason
            elif not self._in_grace(state, now):
                velocity = self._agent_tokens(state, now)
                agent_cap = self.cfg.agent_token_caps.get(item.agent_id)
                if self.cfg.token_velocity_per_min and velocity > int(self.cfg.token_velocity_per_min):
                    cause, reason = "spend", f"token velocity {velocity}/min"
                elif agent_cap and velocity > int(agent_cap):
                    cause, reason = "spend", f"agent token cap {agent_cap} exceeded"
                elif (self.cfg.cost_cap_usd is not None
                      and workspace_spend >= float(self.cfg.cost_cap_usd)
                      and item.agent_id == top_spender):
                    cause, reason = "spend", f"cost cap ${self.cfg.cost_cap_usd:.2f} reached"
                elif not item.progressing:
                    state["no_progress_beats"] = int(state.get("no_progress_beats", 0)) + 1
                    if state["no_progress_beats"] >= NO_PROGRESS_BEATS:
                        cause, reason = "no_progress", "no work evidence for repeated beats"
                else:
                    state["no_progress_beats"] = 0

            before = state.get("level", "healthy")
            if cause:
                level = self._escalate(state, cause, now)
                if cause == "repeat_loop":
                    state["tool_keys"] = []
                elif cause == "error_storm":
                    state["errors"] = []
                elif cause == "spend":
                    state["samples"] = []
                elif cause == "no_progress":
                    state["no_progress_beats"] = 0
                action = self._action_for(level) if level != before else "none"
            else:
                if item.progressing:
                    state["no_progress_beats"] = 0
                stale = now - int(state.get("last_evidence_ms", 0)) >= STALE_EVIDENCE_MS
                if state.get("level", "healthy") != "healthy" and stale:
                    action = "recover" if self._recover(state, now) else "none"
                else:
                    action = "none"
                level = state.get("level", "healthy")

            decisions.append({
                "state": {
                    "agent_id": item.agent_id,
                    "level": level,
                    "cause": state.get("cause", ""),
                    "trips": state.get("trips", 0),
                    "since_ms": state.get("last_evidence_ms", 0),
                },
                "action": action,
                "reason": reason,
            })
        return decisions

    # ---- inspection ------------------------------------------------------

    def level_for(self, agent_id: str) -> str:
        return self._state(agent_id).get("level", "healthy")

    def snapshot(self) -> dict:
        return {
            "enabled": self.cfg.enabled,
            "hard_stop": self.cfg.hard_stop,
            "agents": {
                agent: {"level": state.get("level", "healthy"),
                        "cause": state.get("cause", ""),
                        "trips": state.get("trips", 0),
                        "since_ms": state.get("last_evidence_ms", 0)}
                for agent, state in self.agents.items()
                if state.get("level", "healthy") != "healthy"
            },
        }

    def reset(self, agent_id: str = "") -> None:
        if agent_id:
            self.agents.pop(agent_id, None)
        else:
            self.agents.clear()

    # ---- persistence -----------------------------------------------------

    def to_dict(self) -> dict:
        return {"version": 1, "agents": self.agents}

    @classmethod
    def from_dict(cls, data, cfg: BreakerConfig | None = None) -> "CircuitBreaker":
        breaker = cls(cfg or BreakerConfig())
        agents = {}
        for agent, state in (data or {}).get("agents", {}).items():
            merged = _new_state()
            merged.update(state if isinstance(state, dict) else {})
            agents[agent] = merged
        breaker.agents = agents
        return breaker


def load_breaker(workspace: str, cfg=None) -> CircuitBreaker:
    data = paths.read_json(breaker_path(workspace), default=None)
    return CircuitBreaker.from_dict(data, _breaker_cfg(cfg))


def save_breaker(workspace: str, breaker: CircuitBreaker) -> None:
    paths.write_json(breaker_path(workspace), breaker.to_dict())
