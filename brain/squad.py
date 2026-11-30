# -*- coding: utf-8 -*-
"""Declarative agent squads (OpenRig RigSpec pods).

Manages `squad.yaml` in the workspace ``meta/`` directory. Defines the active
team structure (lead, builder, reviewer, qa) and provides automatic routing
for kanban card transitions and multi-agent coordination.
"""

from pathlib import Path
import yaml

from . import paths
from . import board, const, coordination, events, store, workspaces as ws_mod
from .errors import BrainError



def squad_path(workspace: str = "") -> Path:
    """Return the filesystem path for squad.yaml in the given workspace."""
    slug = workspace or ws_mod.default_workspace()
    ws_root = ws_mod.workspace_dir(slug)
    meta_dir = ws_root / const.META_DIR
    meta_dir.mkdir(parents=True, exist_ok=True)
    return meta_dir / const.SQUAD_FILE


def load_squad(workspace: str = "") -> dict:
    """Load the declared squad for the workspace, or return default structure if none exists."""
    slug = workspace or ws_mod.default_workspace()
    path = squad_path(slug)
    if not path.exists():
        # Fallback to root meta if global/default
        root_path = paths.vault_path() / const.META_DIR / const.SQUAD_FILE
        if root_path.exists():
            path = root_path
        else:
            return {
                "name": f"{slug}-squad",
                "workspace": slug,
                "roles": dict(const.DEFAULT_SQUAD_ROLES),
                "configured": False,
                "path": str(path),
            }

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise BrainError(f"failed to read squad file at {path}: {exc}")

    if not isinstance(data, dict):
        raise BrainError(f"squad.yaml must be a YAML mapping, got {type(data).__name__}")

    raw_roles = data.get("roles") or {}
    # One-time legacy migration on read: pre-Phase-1 files use lead/qa. The
    # canonical rewrite happens on the next save.
    _LEGACY = {"lead": "orchestrator", "qa": "tester"}
    if isinstance(raw_roles, dict):
        raw_roles = {_LEGACY.get(r, r): a for r, a in raw_roles.items()}
    roles = dict(const.DEFAULT_SQUAD_ROLES)
    if isinstance(raw_roles, dict):
        for r, a in raw_roles.items():
            if r in const.SQUAD_ROLES and a:
                resolved = board.resolve_agent(str(a))
                roles[r] = resolved or str(a)

    return {
        "name": data.get("name", f"{slug}-squad"),
        "workspace": slug,
        "roles": roles,
        "configured": True,
        "path": str(path),
    }


def save_squad(data: dict, workspace: str = "") -> dict:
    """Validate and write squad configuration to squad.yaml."""
    slug = workspace or ws_mod.default_workspace()
    path = squad_path(slug)

    roles = data.get("roles") or {}
    if not isinstance(roles, dict):
        raise BrainError("squad 'roles' must be a mapping of role -> agent")

    clean_roles = {}
    for r in const.SQUAD_ROLES:
        val = roles.get(r, const.DEFAULT_SQUAD_ROLES.get(r, ""))
        if val:
            clean_roles[r] = board.resolve_agent(str(val)) or str(val)

    payload = {
        "name": str(data.get("name") or f"{slug}-squad"),
        "workspace": slug,
        "roles": clean_roles,
    }

    try:
        path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    except OSError as exc:
        raise BrainError(f"failed to write squad configuration to {path}: {exc}")

    return {**payload, "configured": True, "path": str(path)}


def set_role(role: str, agent: str, workspace: str = "") -> dict:
    """Assign or reassign an agent to a specific squad role."""
    role = role.strip().lower()
    if role not in const.SQUAD_ROLES:
        raise BrainError(f"unknown squad role '{role}'; choose from {', '.join(const.SQUAD_ROLES)}")

    resolved = board.resolve_agent(agent) or agent.strip()
    if not resolved:
        raise BrainError("agent name cannot be empty")

    squad = load_squad(workspace)
    squad["roles"][role] = resolved
    return save_squad(squad, workspace)


def get_agent(role: str, workspace: str = "") -> str:
    """Return the agent assigned to the given role in the workspace."""
    squad = load_squad(workspace)
    return squad["roles"].get(role, "")


def claim_role(role: str, agent: str, workspace: str = "", reason: str = "") -> dict:
    """An agent claims a specific squad role based on availability."""
    role = role.strip().lower()
    if role not in const.SQUAD_ROLES:
        raise BrainError(f"unknown squad role '{role}'; choose from {', '.join(const.SQUAD_ROLES)}")

    resolved = board.resolve_agent(agent) or agent.strip()
    if not resolved:
        raise BrainError("agent name cannot be empty")

    slug = workspace or ws_mod.default_workspace()
    squad = load_squad(slug)
    old_agent = squad["roles"].get(role, "")
    squad["roles"][role] = resolved
    res = save_squad(squad, slug)

    events.emit("ROLE_CLAIMED", stage="AUTHORIZE", workspace=slug, actor=resolved,
                payload={"role": role, "agent": resolved, "previous": old_agent, "reason": reason})

    why_str = f" ({reason})" if reason else ""
    try:
        coordination.post(
            f"Agent '{resolved}' claimed role '{role}' in squad '{res['name']}'{why_str}",
            workspace=slug, agent=resolved, topic="squad-sync"
        )
    except Exception:
        pass
    return res


def agent_availability(workspace: str = "") -> dict:
    """Inspect live availability and workload for every known agent.

    Returns dict of agent -> {
        'agent': str,
        'installed': bool,
        'active_sessions': list[str],
        'active_session_count': int,
        'state': 'idle' | 'busy — N sessions',
        'is_available': bool,
        'current_role': str,
    }
    """
    slug = workspace or ws_mod.default_workspace()
    from . import agents
    known_agents = [
        "opencode", "agy", "gemini", "codex", "claude", "crush", "freebuff", "hermes"
    ]
    sessions = coordination.list_sessions(workspace=slug, active_only=True)

    sessions_by_agent = {}
    for s in sessions:
        ag = board.resolve_agent(s["fm"].get("agent", ""))
        if ag:
            sessions_by_agent.setdefault(ag, []).append(s)

    squad = load_squad(slug)
    roles = squad.get("roles", {})
    agent_to_role = {a: r for r, a in roles.items()}

    result = {}
    for ag in known_agents:
        inst = agents.installed(ag)
        ag_sessions = sessions_by_agent.get(ag, [])
        count = len(ag_sessions)

        if count > 0:
            tasks = [s["fm"].get("task") or s["fm"].get("task_id") or "" for s in ag_sessions]
            task_str = f" ({tasks[0]})" if tasks and tasks[0] else ""
            session_word = "session" if count == 1 else "sessions"
            state = f"busy — {count} {session_word}{task_str}"
        else:
            state = "idle"

        result[ag] = {
            "agent": ag,
            "installed": inst,
            "active_sessions": [s["id"] for s in ag_sessions],
            "active_session_count": count,
            "state": state,
            "is_available": count == 0 and inst,
            "current_role": agent_to_role.get(ag, const.AGENT_ROLES.get(ag, "builder")),
        }
    return result


def decide_roles(workspace: str = "", force: bool = False, actor: str = "squad") -> dict:
    """Autonomous role decision protocol among agents based on live availability.

    If a role's current assignee is busy with active sessions, or if unassigned,
    the agents autonomously elect an available (idle) agent capable of fulfilling it.
    """
    slug = workspace or ws_mod.default_workspace()
    current_squad = load_squad(slug)
    current_roles = dict(current_squad.get("roles", const.DEFAULT_SQUAD_ROLES))
    avail = agent_availability(slug)

    role_affinities = {
        "orchestrator": ["claude", "hermes", "codex", "gemini", "opencode", "agy"],
        "planner": ["codex", "gemini", "claude", "hermes", "opencode"],
        "builder": ["opencode", "claude", "crush", "freebuff", "codex", "gemini", "agy"],
        "reviewer": ["agy", "gemini", "claude", "opencode", "hermes", "codex"],
        "tester": ["opencode", "crush", "freebuff", "agy", "claude", "gemini"],
    }

    new_roles = dict(current_roles)
    reasons = {}
    assigned_agents = set()

    # 1. Keep currently assigned agents if they are idle and not forcing rebalance
    if not force:
        for role in const.SQUAD_ROLES:
            cur_agent = current_roles.get(role)
            if cur_agent:
                cur_info = avail.get(cur_agent)
                if cur_info and cur_info["is_available"] and cur_agent not in assigned_agents:
                    new_roles[role] = cur_agent
                    assigned_agents.add(cur_agent)
                    reasons[role] = f"{cur_agent} retained (idle)"

    # 2. Re-elect roles that need an available agent
    for role in const.SQUAD_ROLES:
        cur_agent = new_roles.get(role)
        cur_info = avail.get(cur_agent, {})
        needs_election = (
            force
            or not cur_agent
            or not cur_info.get("is_available")
            or list(new_roles.values()).count(cur_agent) > 1
        )

        if needs_election:
            candidates = role_affinities.get(role, list(avail.keys()))
            chosen = None
            # Preference 1: candidate in preference list who is available and not yet assigned
            for cand in candidates:
                c_info = avail.get(cand, {})
                if c_info.get("is_available") and cand not in assigned_agents:
                    chosen = cand
                    break
            # Preference 2: any available agent not yet assigned
            if not chosen:
                for cand, c_info in avail.items():
                    if c_info.get("is_available") and cand not in assigned_agents:
                        chosen = cand
                        break
            # Preference 3: available agent even if already assigned
            if not chosen:
                for cand in candidates:
                    c_info = avail.get(cand, {})
                    if c_info.get("is_available"):
                        chosen = cand
                        break
            # Preference 4: least loaded agent overall
            if not chosen:
                sorted_by_load = sorted(avail.keys(), key=lambda a: avail.get(a, {}).get("active_session_count", 999))
                chosen = sorted_by_load[0] if sorted_by_load else "claude"

            prev_str = cur_agent if cur_agent else "unassigned"
            prev_state = cur_info.get("state", "busy") if cur_info else "unavailable"
            if cur_agent != chosen:
                why = f"elected because {prev_str} is {prev_state}"
            else:
                why = f"retained ({prev_state})"
            new_roles[role] = chosen
            assigned_agents.add(chosen)
            reasons[role] = f"{chosen} {why}"

    changed = new_roles != current_roles
    save_squad({
        "name": current_squad.get("name") or f"{slug}-squad",
        "roles": new_roles,
    }, slug)

    events.emit("ROLES_AUTONOMOUSLY_ASSIGNED", stage="AUTHORIZE", workspace=slug, actor=actor,
                payload={"previous": current_roles, "new": new_roles, "reasons": reasons})
    try:
        coordination.post(
            f"Agents autonomously decided roles based on availability: "
            f"orchestrator={new_roles['orchestrator']}, builder={new_roles['builder']}, "
            f"reviewer={new_roles['reviewer']}, tester={new_roles['tester']}",
            workspace=slug, agent=actor or "squad", topic="squad-sync"
        )
    except Exception:
        pass

    return {
        "workspace": slug,
        "changed": changed,
        "previous_roles": current_roles,
        "roles": new_roles,
        "reasons": reasons,
        "availability": avail,
    }


def route_stage(status: str, workspace: str = "", auto_balance: bool = True) -> str:
    """Return the squad agent designated for a given kanban status stage.

    If auto_balance is True and the designated agent is busy with active sessions,
    the agents autonomously re-balance roles so work routes to an idle agent.
    """
    status = (status or "").lower().strip()
    slug = workspace or ws_mod.default_workspace()
    squad = load_squad(slug)
    roles = squad["roles"]

    if status in ("planning", "backlog", "coordinating"):
        role_key = "orchestrator"
    elif status in ("running", "ready"):
        role_key = "builder"
    elif status in ("review", "blocked"):
        role_key = "reviewer"
    elif status == "done":
        role_key = "tester"
    else:
        role_key = "orchestrator"

    designated = roles.get(role_key) or roles.get("builder", "") or "opencode"

    if auto_balance and designated:
        active = coordination.list_sessions(agent=designated, workspace=slug, active_only=True)
        if active:
            rebalanced = decide_roles(slug)
            designated = rebalanced["roles"].get(role_key) or designated

    return designated


def squad_status(workspace: str = "") -> dict:
    """Collect squad loadout together with live presence and session data."""
    slug = workspace or ws_mod.default_workspace()
    squad = load_squad(slug)
    active_sessions = coordination.list_sessions(workspace=slug, active_only=True)
    avail = agent_availability(slug)

    session_by_agent = {}
    for s in active_sessions:
        ag = s["fm"].get("agent")
        if ag:
            session_by_agent[ag] = {
                "session_id": s["fm"].get("id"),
                "task": s["fm"].get("task", ""),
                "task_id": s["fm"].get("task_id", ""),
                "files": s["fm"].get("files", []),
            }

    members = []
    for role in const.SQUAD_ROLES:
        agent = squad["roles"].get(role, "")
        info = session_by_agent.get(agent)
        members.append({
            "role": role,
            "agent": agent,
            "active": info is not None,
            "session": info,
        })

    return {
        "name": squad["name"],
        "workspace": slug,
        "configured": squad["configured"],
        "path": squad["path"],
        "roles": squad["roles"],
        "members": members,
        "availability": avail,
    }
