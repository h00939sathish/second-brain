# -*- coding: utf-8 -*-
"""Tunables and static tables. No I/O and no imports from other brain modules."""

import os


def program_data_dir(platform: str = "") -> str:
    """The machine-global ProgramData directory, on nt only.

    Read from the shell's known-folder API, NOT the %ProgramData% env var: agents run
    as processes that can export variables, and the trust anchor must not move because
    one did. 'C:\\ProgramData' is the documented system default and the fallback if the
    API call fails — never an agent-controllable value either way.
    """
    if (platform or os.name) != "nt":
        return ""
    import ctypes
    import uuid
    buf = ctypes.c_wchar_p()
    try:
        # FOLDERID_ProgramData {62AB5FE9-1D31-4A9F-A45A-A92DCBED443B}
        guid = uuid.UUID("{62AB5FE9-1D31-4A9F-A45A-A92DCBED443B}")
        hr = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.c_char_p(guid.bytes_le), 0, None, ctypes.byref(buf))
        if hr == 0 and buf.value:
            return buf.value
    finally:
        ctypes.windll.ole32.CoTaskMemFree(buf)
    return "C:\\ProgramData"

# ---- claim lifecycle ----
STATUSES = ("active", "needs_revalidation", "superseded", "expired", "disputed")
WITHHELD_STATUSES = ("needs_revalidation", "expired", "superseded", "disputed")
CLAIM_MATURITIES = ("provisional", "established", "canonical")
DEFAULT_CLAIM_MATURITY = "provisional"

# ---- kanban / task lifecycle ----
TASK_STATUSES = ("backlog", "blocked", "planning", "coordinating", "ready", "running", "review", "done")

# ---- budgets / defaults ----
L0_BUDGET = 2200
L0_MAX_LINE = 140
SESSION_STALE_HOURS = 24
DEFAULT_LEASE_MINS = 30
CONTEXT_TTL_DAYS = 7
GLOBAL_WORKSPACE = "global"
DAEMON_HEARTBEAT_SECONDS = 30
MAX_DISPATCH_LOG_LINES = 20
# Seconds a freshly launched builder gets to produce its first byte of output
# before dispatch declares the ride dead (injectable per call; these are the
# defaults). A silently hanging run is worse than a refused one: the board
# looks busy while nothing happens.
DISPATCH_STALL_SECONDS = 60.0
DISPATCH_STALL_POLL_SECONDS = 0.2

# ---- file/dir names ----
META_DIR = "meta"
WORKSPACES_DIR = "workspaces"
CONFIG_NAME = "config.json"
WORKSPACES_NAME = "workspaces.json"
L0_NAME = "l0_pointers.md"
DB_NAME = "search_index.db"
HEARTBEAT_NAME = "daemon_heartbeat.json"
WORKSPACE_MARKER = ".brain-workspace"

# ---- squads (OpenRig RigSpec pods) ----
SQUAD_FILE = "squad.yaml"
# ---- canonical roles: one vocabulary for debate, squad, and the gate ----
ROLES = ("orchestrator", "planner", "builder", "reviewer", "tester")
ROLE_DUTIES = {
    "orchestrator": "Chair. Summarise the disagreement, name what is genuinely unresolved, and state what evidence would settle it.",
    "planner": "Draft the position. Argue what the evidence supports, and what would change your mind.",
    "builder": "Decide what to actually do with it: build, defer, or delete. Say which file you would touch first.",
    "reviewer": "Attack it. Name the specific claim that is unsupported, the file:line that breaks it, and the strongest argument against your own prior.",
    "tester": "Prove it. Write and run the test that would catch the failure, and report the measured result.",
}
SQUAD_ROLES = ROLES
DEFAULT_SQUAD_ROLES = {
    "orchestrator": "claude",
    "planner": "codex",
    "builder": "codex",
    "reviewer": "agy",
    "tester": "opencode",
}

WS_SUBDIRS = ("claims", "specs", "tasks", "sessions", "context", "context/archive", "logs", "events", "receipts", "deliberation", "messages")
EVENT_SCHEMA_VERSION = 1
EVENT_STAGES = ("PROPOSE", "AUTHORIZE", "OBSERVE", "RECORD")

# ---- topology & routing (INV-003 & OpenRig topology) ----
TOPOLOGY_FILE = "topology.yaml"
EDGE_KINDS = ("delegates_to", "can_observe", "collaborates_with", "escalates_to", "spawned_by")

# ---- hot-potato closure contract ----
CLOSURE_REASONS = (
    "handed_off",
    "completed",
    "blocked",
    "denied",
    "canceled",
    "no-follow-on",
    "escalation",
)
MESSAGES_DIR = "messages"
GRANTS_DIR = "grants"

# ---- deliberation layer (INV-008) ----
DELIBERATION_DIR = "deliberation"
DELIBERATION_MESSAGE_TYPES = (
    "QUESTION",
    "PROPOSAL",
    "ANSWER",
    "OBJECTION",
    "SUGGESTION",
    "DEPENDENCY",
    "WARNING",
    "HANDOFF",
    "EVIDENCE",
    "ACKNOWLEDGEMENT",
)
DELIBERATION_SEVERITIES = ("low", "medium", "high", "blocking")
DELIBERATION_PRESENCE_STATES = ("ANALYZING", "PROPOSING", "REVIEWING", "OBJECTING", "IDLE")

# ---- default role affinity per agent (a starting suggestion, NOT a constraint) ----
AGENT_ROLES = {
    "codex": "planner",
    "opencode": "builder",
    "claude": "builder",
    "claude-code": "builder",
    "qoder": "builder",
    "crush": "builder",
    "antigravity": "reviewer",
    "agy": "reviewer",
    "gemini": "reviewer",
    "hermes": "orchestrator",
    "freebuff": "builder",
    "operator": "operator",
}

# Every known agent CLI. `bins` is tried in order through shutil.which(), so the
# same table serves Windows, macOS and Linux without any platform branching.
# `paths` are HOME-relative install locations for CLIs that ship outside PATH.
AGENT_CLIS = {
    "codex": {
        "bins": ("codex", "codex.cmd", "codex.exe"),
        "args": ("exec", "-"),
        "stdin": True,
        "label": "Codex",
    },
    "opencode": {
        "bins": ("opencode", "opencode.cmd", "opencode.exe"),
        # --standalone --auto gives this host a working headless route; the bare
        # `run` form hung silently here (35 min, zero bytes out, no session).
        "args": ("run", "--standalone", "--auto"),
        # No default model on purpose: a frozen id goes stale silently (the old
        # `opencode/glm-5.3-flash-free` was dead), so dispatch resolves it from
        # the seat's live catalogue via models.resolve_dispatch_profile. Kept as
        # the slot's shape, appended only when nothing else supplied one.
        "model": "",
        "stdin": True,
        "label": "opencode",
    },
    "claude": {
        "bins": ("claude", "claude.cmd", "claude.exe"),
        "args": ("-p",),
        "stdin": True,
        "label": "Claude Code",
    },
    "qoder": {
        "bins": ("qodercli", "qodercli.cmd", "qodercli.exe", "qoder", "qoder.cmd", "qoder.exe"),
        "paths": (".qoder/bin/qodercli/qodercli.exe", ".qoder/entry/qoder.cmd"),
        "args": ("-p",),
        "stdin": True,
        "label": "Qoder",
    },
    "agy": {
        "bins": ("agy", "antigravity", "agy.exe", "agy.cmd"),
        "args": (),
        "prompt_arg": "--prompt",
        "stdin": True,
        "label": "Antigravity",
    },
    "gemini": {
        "bins": ("gemini", "gemini.cmd", "gemini.exe"),
        "args": (),
        "stdin": True,
        "label": "Gemini CLI",
    },
    "crush": {
        "bins": ("crush", "crush.exe"),
        "args": ("run",),
        "stdin": True,
        "label": "Crush",
    },
    "freebuff": {
        "bins": ("freebuff", "freebuff.cmd", "freebuff.exe"),
        "args": ("run",),
        "stdin": True,
        "label": "Freebuff",
    },
    "hermes": {
        "bins": ("hermes", "hermes.cmd", "hermes.exe"),
        "args": ("chat",),
        "stdin": True,
        "label": "Hermes",
    },
}

# Multi-role capabilities: roles an agent is equipped to perform based on availability
AGENT_CAPABILITIES = {
    "codex": ("planner", "builder", "reviewer", "lead"),
    "opencode": ("builder", "qa", "reviewer", "lead", "planner"),
    "claude": ("lead", "builder", "reviewer", "planner", "qa"),
    "qoder": ("builder", "reviewer", "qa", "planner", "lead"),
    "agy": ("reviewer", "builder", "qa", "lead"),
    "gemini": ("reviewer", "planner", "builder", "qa"),
    "crush": ("builder", "qa", "reviewer"),
    "freebuff": ("builder", "qa", "reviewer"),
    "hermes": ("orchestrator", "lead", "planner", "reviewer"),
}

# Aliases accepted on the command line / in task frontmatter.
AGENT_ALIASES = {
    "claude-code": "claude",
    "qoder-cli": "qoder",
    "qodercli": "qoder",
    "antigravity": "agy",
    "antigravity-cli": "agy",
    "antigravity-ide": "agy",
    "open-code": "opencode",
}

# ---- routing: keyword sets that mark a request as needing the full pipeline ----
COMPLEX_KEYWORDS = (
    "refactor", "migrate", "architecture", "implement", "build", "feature",
    "pipeline", "database", "redesign", "endpoint", "oauth", "jwt", "schema",
    "concurrency", "migration", "breaking change",
)
ROUTING_THRESHOLD = 3

# ---- per-dispatch reasoning effort (spec-20261214-68fa3f) ----
# Ordered cheapest -> most expensive. Which one a dispatch gets is decided from
# the card (models.classify_task_effort), never from a frozen default.
REASONING_EFFORTS = ("low", "medium", "high", "xhigh")

# A card touching one of these is trust- or money-shaped: the extra reasoning
# budget is cheaper than a missed authorization check.
SECURITY_SENSITIVE_PATHS = (
    "brain/service.py",
    "brain/grants.py",
    "tools/brain-witness.py",
    "brain/http.py",
    "brain/attest.py",
)

# ---- agent display metadata (shared by the dashboard) ----
AGENT_META = {
    "codex": {"code": "CX", "name": "Codex (Planner)", "color": "#a855f7"},
    "claude": {"code": "CL", "name": "Claude Code (Builder)", "color": "#f97316"},
    "opencode": {"code": "OC", "name": "opencode (Builder)", "color": "#10b981"},
    "agy": {"code": "AG", "name": "Antigravity (Reviewer)", "color": "#06b6d4"},
    "gemini": {"code": "GM", "name": "Gemini (Reviewer)", "color": "#06b6d4"},
    "crush": {"code": "CR", "name": "Crush (Builder)", "color": "#eab308"},
    "hermes": {"code": "HE", "name": "Hermes (Orchestrator)", "color": "#3b82f6"},
    "freebuff": {"code": "FB", "name": "Freebuff (Builder)", "color": "#ec4899"},
}
DEFAULT_AGENT_META = {"code": "AG", "name": "Agent", "color": "#64748b"}

# ---- claim schema ----
CLAIM_FM_ORDER = (
    "id", "claim", "status", "confidence", "workspace", "scope", "created",
    "reviewed_at", "source", "tags", "supersedes", "superseded_by",
    "disputed_by", "dispute_reason", "promoted_from",
    "verified_commit", "depends_on",
)
CLAIM_REQUIRED = ("id", "claim", "status", "confidence", "created")

SPEC_FM_ORDER = ("id", "title", "project", "workspace", "phases", "created", "updated")
SPEC_REQUIRED = ("id", "title", "created")

TASK_FM_ORDER = ("id", "title", "project", "workspace", "spec_id", "phase", "agent",
                 "status", "files", "depends_on", "closure_reason", "closure_target",
                 "closure_notes", "created", "updated")
TASK_REQUIRED = ("id", "title", "status", "created")

SESSION_FM_ORDER = ("id", "agent", "project", "workspace", "task", "task_id", "branch",
                    "worktree", "status", "files", "lease_expires", "started", "updated",
                    "ended", "target_agent", "test_status")
SESSION_REQUIRED = ("id", "agent", "status", "started")

CONTEXT_FM_ORDER = ("id", "agent", "project", "workspace", "tags", "created",
                    "promoted_to")
CONTEXT_REQUIRED = ("id", "agent", "created")

# ---- trust zones ---------------------------------------------------------
# The workspace is not one trust blob. What each zone permits, and who may change it,
# differs — which is the distinction the control plane was missing when every path under
# workspaces/ was excluded from integrity checking.
ZONE_CODE = "code"            # source an agent may edit while holding a lease
ZONE_STATE = "state"          # cards, sessions, notes: brain writes, agent may not hand-edit
ZONE_EVIDENCE = "evidence"    # receipts, transcripts: only the witness may write
ZONE_POLICY = "policy"        # topology, grants: only a human pin may change
ZONE_TRANSIENT = "transient"  # editor and lock files nobody is asked to justify

def witness_binary_for(platform: str = "") -> str:
    """Fixed, non-user-writable install path for the privileged witness.

    POSIX keeps the existing binary at /usr/local/bin/brain-witness. Windows installs
    it under the system ProgramData, which a standard user cannot write — the same
    trick /usr/local/bin plays against uid 1000.
    """
    platform = platform or os.name
    if platform != "nt":
        return "/usr/local/bin/brain-witness"
    return os.path.join(program_data_dir(platform), "second-brain", "bin",
                        "brain-witness.exe")


WITNESS_BINARY = witness_binary_for(os.name)


def fixed_path_for(platform: str = "") -> str:
    """The child gets this PATH and nothing else, and `permitted()` resolves
    allow-listed names against it. POSIX unchanged; Windows resolves against
    the ProgramData bin directory only."""
    platform = platform or os.name
    if platform != "nt":
        return "/usr/local/sbin:/usr/local/bin:/usr/bin"
    return os.pathsep.join([os.path.join(program_data_dir(platform), "second-brain", "bin")])


FIXED_PATH = fixed_path_for()


def witness_invocation_for(platform: str, sub_args: list,
                           password: bool = False) -> list | None:
    """How a vault process asks the privileged witness to run `sub_args`.

    One dispatch point for every call site, so no command name or shell keyword is
    hardcoded again. POSIX shells out to sudo — NOPASSWD (-n) for subcommands the
    agent may invoke itself, a real password prompt for the human-gated ones. nt
    dispatches to the W2 witness service: if the witness binary is installed on disk,
    return the binary invocation directly; if the binary does not exist, return None
    so callers refuse explicitly (fail-closed).
    """
    if platform == "nt":
        binary = witness_binary_for(platform)
        if not os.path.isfile(binary):
            return None
        return [binary] + list(sub_args)
    return ["sudo"] + ([] if password else ["-n"]) \
        + [witness_binary_for(platform)] + list(sub_args)


def witness_invocation(sub_args: list, password: bool = False) -> list | None:
    """The live dispatch for this host; see `witness_invocation_for`."""
    return witness_invocation_for(os.name, sub_args, password=password)



def zone_for_path(path: str) -> str:
    """Classify a vault-relative path into its trust zone."""
    p = str(path or "").replace("\\", "/").lstrip("./")
    parts = [seg for seg in p.split("/") if seg]
    if parts[-1] == "topology.yaml" or parts[-1] == "topology.pin.json" \
            or "grants" in parts or "meta" in parts:
        return ZONE_POLICY
    if "receipts" in parts or "logs" in parts:
        return ZONE_EVIDENCE
    if "messages" in parts:
        return ZONE_EVIDENCE
    if p.startswith(".obsidian/") or p in (".lock", ".gitignore") or p.endswith(".tmp"):
        return ZONE_TRANSIENT
    if parts[:1] == ["workspaces"]:
        return ZONE_STATE
    if parts[:1] in (["brain"], ["tests"], ["src"], ["tools"], ["mcp"]) or p.endswith(".py"):
        return ZONE_CODE
    return ZONE_STATE


# ---- session grants & MCP exposure (spec-20261214-5bc688) -----------------
# A dispatched agent carries `sbg_<grant_id>.<secret>` instead of the shared
# .trust/http-token. The secret itself is never stored: `token_hash` is SHA-256.
SESSION_TOKEN_ENV = "BRAIN_SESSION_TOKEN"
SESSION_GRANT_MAX_TTL_SECONDS = 28800  # 8 hours; a dispatch outliving this is a leak

# Tool names are the MCP surface, so these tables stay plain strings (no imports).
SESSION_CORE_TOOLS = (
    "brain_bootstrap", "brain_whoami", "brain_doctor", "brain_workspaces",
    "brain_start", "brain_update", "brain_reserve", "brain_check_files",
    "brain_end", "brain_sessions", "brain_post", "brain_read", "brain_wait",
    "brain_recall", "brain_related", "brain_tasks", "brain_next", "brain_specs",
    "brain_route", "brain_models", "brain_squad", "brain_role", "brain_status",
    "brain_brief", "brain_capabilities",
)
ROLE_TOOL_ALLOWLIST = {
    "orchestrator": frozenset(SESSION_CORE_TOOLS + (
        "brain_task_create", "brain_move", "brain_spec_create", "brain_dispatch",
        "brain_auto_cycle", "brain_runs", "brain_sweep", "brain_mission_control_state",
    )),
    "planner": frozenset(SESSION_CORE_TOOLS + (
        "brain_task_create", "brain_move", "brain_spec_create", "brain_dispatch",
        "brain_auto_cycle",
    )),
    "builder": frozenset(SESSION_CORE_TOOLS + (
        "brain_claim", "brain_elevate", "brain_promote", "brain_task_create",
        "brain_move", "brain_spec_create", "brain_verify",
    )),
    "reviewer": frozenset(SESSION_CORE_TOOLS + (
        "brain_review", "brain_dispute", "brain_supersede", "brain_verify",
        "brain_move",
    )),
    "tester": frozenset(SESSION_CORE_TOOLS + (
        "brain_claim", "brain_review", "brain_verify", "brain_move",
    )),
}
# mcpfs calls a tool with a 5s ceiling; brain_wait is a long poll by design.
MCPFS_BLOCKED_TOOLS = frozenset({"brain_wait"})

# Who may move a card *into* each column. Only a reviewer may close a card.
TASK_MOVE_ROLE_RULES = {
    "backlog": frozenset({"planner", "orchestrator"}),
    "blocked": frozenset({"planner", "builder", "reviewer", "tester", "orchestrator"}),
    "planning": frozenset({"planner", "orchestrator"}),
    "coordinating": frozenset({"orchestrator", "planner"}),
    "ready": frozenset({"planner", "orchestrator", "builder"}),
    "running": frozenset({"builder", "planner", "orchestrator"}),
    "review": frozenset({"builder", "tester", "planner", "orchestrator"}),
    "done": frozenset({"reviewer"}),
}

# Read-only MCP resources as `(uri, mimeType, ttlMs, description)`. Fixed URIs so
# mcpfs can discover them at mount time; `ttlMs` is the shim's cache hint (0 = always
# re-read), not a promise the data is frozen.
MCP_FIXED_RESOURCES = (
    ("brain://session/BRIEF.md", "text/markdown", 5000,
     "Role duties, L0 brief, and read-only rules"),
    ("brain://session/whoami.json", "application/json", 0,
     "Bound seat, role, workspace, and active session"),
    ("brain://session/work/task.md", "text/markdown", 0,
     "Active task card for this session"),
    ("brain://session/work/spec.md", "text/markdown", 5000,
     "Upstream spec linked to the active task"),
    ("brain://session/work/leases.txt", "text/plain", 0,
     "Currently leased files for this session"),
    ("brain://session/work/scratchpad.md", "text/markdown", 0,
     "Recent context notes for this workspace/task"),
    ("brain://workspace/board.md", "text/markdown", 0,
     "Workspace kanban snapshot"),
    ("brain://workspace/claims.jsonl", "application/x-ndjson", 0,
     "Active workspace + global claims"),
    ("brain://session/ecc.md", "text/markdown", 10000,
     "Role-scoped ECC rules and allowed skills"),
)


DEFAULT_CONFIG = {
    "vault_version": 5,
    "sweep": {"expire_unreviewed_after_days": 120, "stale_after_days": 90},
    "recall": {"withhold": list(WITHHELD_STATUSES)},
    "session": {"stale_after_hours": SESSION_STALE_HOURS,
                "default_lease_mins": DEFAULT_LEASE_MINS},
    "context": {"default_limit": 20, "ttl_days": CONTEXT_TTL_DAYS},
    "pipeline": {"roles": AGENT_ROLES, "complex_keywords": list(COMPLEX_KEYWORDS),
                 "complexity_threshold": ROUTING_THRESHOLD},
    "search": {"engine": "sqlite_fts5", "algorithm": "bm25"},
    "vcs": {"auto_commit": True},
    "enforce": {"lease_conflicts": True, "review_gate": True},
    "breaker": {
        "enabled": True,
        "hard_stop": False,
        "repeated_tool_limit": 8,
        "error_storm_limit": 5,
        "token_velocity_per_min": 60000,
        "cost_cap_usd": None,
        "agent_token_caps": {},
    },
}
