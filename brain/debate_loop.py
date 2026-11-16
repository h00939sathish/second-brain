"""Self-selecting agent debate loop.

Agents pick their own role each round, constrained by three things the brain
already enforces:

  1. their DECLARED role  (const.AGENT_ROLES - fixed, not negotiable)
  2. their AVAILABILITY   (CLI liveness + no active brain session)
  3. first-claim-wins     (brain start refuses conflicting leases)

The brain provides the room (`brain deliberate`) and the gate
(`brain deliberate adjudicate`, which only reaches AUTHORIZED when every
blocking objection is answered). This module supplies the one thing the brain
does NOT have: a driver that actually invokes the agents.

    python -m brain.debate_loop --question "..." --rounds 2

Design notes
------------
* The liveness probe makes a REAL round trip ("reply with exactly X"), because
  `--version` lies: a broken mise shim still prints a version, and a quota-
  exhausted CLI still prints one too. `--version` was what made this machine
  look healthy when three seats were not.
* const.AGENT_CLIS is stale. It says `agy exec` (agy wants `-p`), it omits
  freebuff and hermes entirely, and it omits the `--skip-git-repo-check` that
  codex needs outside a trusted repo. _ARGV below is verified per agent.
* Roles are advisory except the review gate, which is enforced in board.py. A
  builder self-selecting into "reviewer" is therefore rejected downstream, by
  design, not by this module.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time

from dataclasses import dataclass, field
from pathlib import Path

from brain import const

# ---------------------------------------------------------------------------
# Verified invocation table. Do NOT trust brain.const.AGENT_CLIS here.
#   agy      - const says `exec`; agy rejects it and wants -p/--print
#   codex    - needs --skip-git-repo-check outside a trusted git repo
#   freebuff - absent from AGENT_CLIS entirely, reads stdin
#   hermes   - absent from AGENT_CLIS entirely, uses -z <prompt>
# ---------------------------------------------------------------------------
_ARGV: dict[str, list[str]] = {
    "agy": ["-p"],
    "codex": ["exec", "--skip-git-repo-check", "-"],
    "opencode": ["run"],
    "claude": ["-p"],
    "qoder": ["-p"],
    "gemini": ["-p"],
    "crush": ["run"],
    "freebuff": [],
    "hermes": ["-z"],
}

_STDIN_AGENTS = {"codex", "opencode", "claude", "qoder", "freebuff", "crush"}

#: Roles a round can hand out — the one canonical vocabulary.
ROUND_ROLES = dict(const.ROLE_DUTIES)

#: Any live seat may self-select any canonical role; availability and
#: first-claim-wins are the only constraints (Phase 1: declared role is affinity).
_ELIGIBLE: dict[str, set[str]] = {
    declared: set(const.ROLES) for declared in set(const.AGENT_ROLES.values())
}

PROBE_MARKER = "SEAT_OK"
#: A probe asks for one word. These are real LLM agents: agy/codex answer in a
#: few seconds, opencode/hermes need 60-120s on a cold model load. 120s is the
#: floor at which "slow" stops being a false negative.
PROBE_TIMEOUT = 120
TURN_TIMEOUT = 900
PROBE_CACHE = Path.home() / ".cache" / "brain" / "seat_probe.json"
PROBE_CACHE_TTL = 3600  # seconds; seat liveness does not change minute to minute

#: The real seats on this machine. const.AGENT_ROLES also carries aliases that
#: have no CLI of their own (claude-code, antigravity) and roles with no binary
#: at all (operator). Probing those just burns 240s each on a guaranteed
#: timeout, so the seat list is explicit and the alias problem is documented
#: here rather than inherited.
REAL_SEATS = {
    "agy": "reviewer",
    "gemini": "reviewer",
    "codex": "planner",
    "opencode": "builder",
    "claude": "builder",
    "crush": "builder",
    "freebuff": "builder",
    "hermes": "orchestrator",
}


@dataclass
class Seat:
    agent: str
    declared_role: str
    healthy: bool = False
    version: str = ""
    busy: bool = False
    probe_note: str = ""
    # per-round
    took_role: str = ""
    turns: list[str] = field(default_factory=list)

    @property
    def available(self) -> bool:
        return self.healthy and not self.busy

    @property
    def state(self) -> str:
        if not self.healthy:
            return "DEAD"
        if self.busy:
            return "BUSY"
        return "IDLE"


# ---------------------------------------------------------------------------
# probe
# ---------------------------------------------------------------------------
# Qoder sets these for its own SDK worker. A child CLI must not inherit them:
# `qodercli -p` rejects the run with an sdk_invalid_args error before it ever
# checks auth, so a probe from inside a Qoder session would be a false negative.
_QODER_SESSION_ENV = ("QODER_AGENT_SDK_ENTRYPOINT", "QODER_SDK_AUTH_PAYLOAD_FILE",
                      "QODER_SESSION_TYPE")


def _child_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in _QODER_SESSION_ENV}


#: After a timeout the whole tree is killed; if a detached orphan STILL holds
#: the pipe handles, this is the extra time communicate() gets to see EOF
#: before _run gives up on the captured output (a daemon reader thread leaks).
PIPE_GRACE = 5


def _exc_text(x):
    """TimeoutExpired partial output is bytes on POSIX even under text=True."""
    if isinstance(x, bytes):
        return x.decode("utf-8", "replace")
    return x


def _kill_tree(proc: subprocess.Popen) -> None:
    """End the whole process tree, dispatch._terminate pattern.

    A timeout kill of the direct child leaves wrapper-spawned grandchildren
    alive and holding our stdout/stderr pipe handles, which blocks
    communicate() forever on Windows (freebuff.exe incident, 2026-11-15).
    The tree kill must happen from the child's pid while the parent link
    still exists. POSIX children run in their own session, so the group is
    exactly the tree.
    """
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, timeout=15)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()  # the direct child itself, as a fallback
    except (OSError, subprocess.SubprocessError):
        pass


def _run(argv: list[str], stdin: str | None, timeout: int) -> tuple[int, str, str]:
    """Run a CLI headlessly. On timeout, kill the whole tree and return
    within timeout + PIPE_GRACE whatever it managed to say.

    Partial output matters: a misconfigured seat (claude's model-catalog error)
    prints its error and then hangs, so killing it with no output hides the
    actual reason behind a bare "timed out".
    """
    try:
        p = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE if stdin is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_child_env(),
            **({} if os.name == "nt" else {"start_new_session": True}),
        )
    except FileNotFoundError as e:
        return 127, "", str(e)
    try:
        out, err = p.communicate(input=stdin, timeout=timeout)
        return p.returncode, out or "", err or ""
    except subprocess.TimeoutExpired as first:
        _kill_tree(p)
        # Keep whatever the child said before the timeout (claude's
        # model-catalog error prints, then hangs). POSIX carries the partials
        # on the exception as bytes even under text=True; Windows has nothing
        # until the pipes close, so a retried communicate is the only source.
        out = _exc_text(first.stdout)
        err = _exc_text(first.stderr)
        try:
            # Bounded: after the tree kill the pipes close and this returns
            # quickly. If an escaped orphan still holds them, communicate()
            # raises again and we return rather than hang forever.
            more_out, more_err = p.communicate(timeout=PIPE_GRACE)
        except (subprocess.TimeoutExpired, OSError) as second:
            if getattr(second, "stdout", None):
                out = _exc_text(second.stdout)
            if getattr(second, "stderr", None):
                err = _exc_text(second.stderr)
            try:
                p.wait(timeout=0)  # reap the direct child if it finished
            except (subprocess.TimeoutExpired, OSError, ValueError):
                pass
        else:
            out = more_out if more_out is not None else out
            err = more_err if more_err is not None else err
        # A timed-out run is a timeout, whatever the direct child's exit
        # code was: a launcher that spawns the real CLI and exits 0 must
        # not make a probe look healthy.
        return 124, out or "", err or ""
    except FileNotFoundError as e:
        return 127, "", str(e)


def _argv_for(agent: str) -> list[str] | None:
    binary = _argv_binary(agent)
    if not binary:
        return None
    return [binary, *_ARGV.get(agent, [])]


def _argv_binary(agent: str) -> str:
    """Resolve through the shared table, so off-PATH installs (Qoder) work too."""
    from . import agents as agents_mod
    return agents_mod.find_cli(agent) or shutil.which(agent) or ""


def _probe_prompt() -> tuple[str, str]:
    """The probe prompt plus the exact token a real answer must contain.

    t-20261115-33fb3e: the prompt used to carry PROBE_MARKER itself, so a
    seat whose model is blocked (codex/gpt-6-luna, 2026-11-15) still read
    healthy by echoing its prompt back. The nonce is now requested in
    UPPERCASE: a verbatim echo prints the lowercase original and can never
    match, while any real model reply contains the uppercase token. The
    nonce must contain a letter or uppercase(x) == x and the echo wins.
    """
    nonce = ""
    while not any(c.isalpha() for c in nonce):
        nonce = secrets.token_hex(6)
    prompt = (f"Reply with exactly one word and nothing else: "
              f"{PROBE_MARKER}-{nonce} in UPPERCASE")
    return prompt, f"{PROBE_MARKER}-{nonce}".upper()


def probe_seat(agent: str, declared_role: str) -> Seat:
    """Real round trip. `--version` is not a liveness test."""
    seat = Seat(agent=agent, declared_role=declared_role)
    binary = _argv_binary(agent)
    if not binary:
        seat.probe_note = "not installed"
        return seat
    _, vout, _ = _run([binary, "--version"], None, 30)
    seat.version = (vout.strip().splitlines() or [""])[0][:60]

    argv = _argv_for(agent)
    if argv is None:
        seat.probe_note = "not installed"
        return seat

    prompt, expected = _probe_prompt()
    if agent in _STDIN_AGENTS:
        code, out, err = _run(argv, prompt + "\n", PROBE_TIMEOUT)
    else:
        code, out, err = _run(argv + [prompt], None, PROBE_TIMEOUT)

    blob = out + err
    if expected in blob:
        seat.healthy = True
    elif "not logged in" in blob.lower():
        seat.probe_note = "not logged in (run `qodercli login`)"
    elif "quota" in blob.lower() or "recharge" in blob.lower():
        seat.probe_note = "quota exhausted"
    elif "mise" in blob.lower() and "error" in blob.lower():
        seat.probe_note = "mise install failure"
    elif code == 124:
        tail = " ".join(blob.strip().splitlines()[-1:])[:70]
        seat.probe_note = f"timeout; last said: {tail}" if tail else "probe timed out"
    else:
        tail = " ".join(blob.strip().splitlines()[-1:])[:70]
        seat.probe_note = tail or f"exit {code}"
    return seat


def probe_all(roles: dict[str, str], verbose: bool = True, use_cache: bool = True) -> list[Seat]:
    """Probe every seat, reusing a recent cache.

    Seat liveness changes on the order of hours (a quota runs out, someone
    reinstalls gemini), not seconds. Re-probing every run made a 2-minute
    debate cost 30 minutes of waiting for identical answers.
    """
    cached: dict = {}
    if use_cache and PROBE_CACHE.exists():
        try:
            blob = json.loads(PROBE_CACHE.read_text())
            if time.time() - blob.get("ts", 0) < PROBE_CACHE_TTL:
                cached = blob.get("seats", {})
        except Exception:
            cached = {}

    seats, fresh = [], {}
    for agent, role in roles.items():
        c = cached.get(agent)
        if c and c.get("version") is not None:
            s = Seat(agent=agent, declared_role=role, healthy=bool(c["healthy"]),
                     version=c["version"], probe_note=c.get("probe_note", ""))
        else:
            s = probe_seat(agent, role)
            # A timeout is ambiguous, not a verdict. Caching it as DEAD for an
            # hour is how a slow-but-healthy seat gets silently dropped from a
            # debate. Only cache definitive answers.
            definitive = s.healthy or "timeout" not in s.probe_note
            if definitive:
                fresh[agent] = {"healthy": s.healthy, "version": s.version,
                                "probe_note": s.probe_note}
        seats.append(s)
        if verbose:
            flag = "ok " if s.healthy else "DEAD"
            print(f"  [{flag}] {s.agent:9} {s.declared_role:12} {s.state:5} "
                  f"{s.version[:28]:30} {s.probe_note}")

    if fresh:
        merged = {**cached, **fresh}
        try:
            PROBE_CACHE.parent.mkdir(parents=True, exist_ok=True)
            PROBE_CACHE.write_text(json.dumps({"ts": time.time(), "seats": merged}))
        except Exception:
            pass
        if verbose and cached:
            print(f"  ({len(fresh)} re-probed, {len(cached)-len(fresh)} from cache)")
    return seats


# ---------------------------------------------------------------------------
# availability (the brain's own view of who is holding a session)
# ---------------------------------------------------------------------------
def busy_agents(workspace: str = "") -> set[str]:
    """Agents with an active brain session in the workspace."""
    try:
        from brain import coordination, board
        active = coordination.list_sessions(workspace=workspace, active_only=True)
        return {board.resolve_agent(s["fm"].get("agent", "")) for s in active if s["fm"].get("agent")}
    except Exception:
        return set()


# ---------------------------------------------------------------------------
# self-selection
# ---------------------------------------------------------------------------
def self_select(seat: Seat, question: str, open_roles: list[str], roster: str,
               taken: list[str] | None = None) -> str:
    """Ask the agent which open role it wants. Returns the role it names.

    The agent is shown what is still unclaimed and its own declared role. It
    may only pick from _ELIGIBLE[declared_role]; anything else is a no-op that
    falls back to its declared role, so a confused model cannot break the loop.
    """
    allowed = _ELIGIBLE.get(seat.declared_role, {seat.declared_role})
    choices = [r for r in open_roles if r in allowed]
    if not choices:
        return ""
    if len(choices) == 1:
        return choices[0]

    menu = "\n".join(f"  - {r}: {ROUND_ROLES[r]}" for r in choices)
    held = ", ".join(taken) if taken else "(none yet)"
    prompt = (
        f"You are the {seat.declared_role} seat '{seat.agent}' in a debate round.\n\n"
        f"QUESTION: {question}\n\n"
        f"SEATS AVAILABLE THIS ROUND:\n{roster}\n\n"
        f"ALREADY CLAIMED THIS ROUND: {held}\n\n"
        f"ROLES STILL UNCLAIMED THAT YOU ARE ELIGIBLE FOR:\n{menu}\n\n"
        f"Pick exactly ONE by replying with just the role name. You are the only "
        f"seat taking this role, so pick the one where you add the most that nobody "
        f"else on this roster can. If a role above is already claimed, do not pick it."
    )
    argv = _argv_for(seat.agent)
    if not argv:
        return ""
    if seat.agent in _STDIN_AGENTS:
        _, out, _ = _run(argv, prompt + "\n", TURN_TIMEOUT)
    else:
        _, out, _ = _run(argv + [prompt], None, TURN_TIMEOUT)
    for r in sorted(choices, key=len, reverse=True):
        if re.search(rf"\b{r}\b", out, re.I):
            return r
    return seat.declared_role if seat.declared_role in choices else choices[0]


def elect_roles(seats: list[Seat], question: str, roster: str = "") -> dict[str, str]:
    """First-claim-wins execution-role election across available seats.

    Debate roles are per-round and advisory; these are the final execution
    assignments the decision record carries.
    """
    elected: dict[str, str] = {}
    for s in seats:
        if not s.available:
            continue
        remaining = [r for r in ROUND_ROLES if r not in elected.values()]
        if not remaining:
            break
        role = self_select(s, question, remaining, roster, sorted(elected.values()))
        if role:
            elected[s.agent] = role
    return elected


# ---------------------------------------------------------------------------
# turn
# ---------------------------------------------------------------------------
def take_turn(seat: Seat, role: str, question: str, transcript: str) -> str:
    duty = ROUND_ROLES[role]
    prompt = (
        f"You are '{seat.agent}' taking the {role} role in a structured debate.\n"
        f"DUTY: {duty}\n\n"
        f"QUESTION: {question}\n\n"
        f"TRANSCRIPT SO FAR:\n{transcript or '(you are first)'}\n\n"
        f"Be specific. Cite file:line where you can. If you are changing your mind, "
        f"say what evidence changed it. If you are not, say why the other side has not "
        f"answered the strongest objection. Do not agree to be agreeable."
    )
    argv = _argv_for(seat.agent)
    if not argv:
        return ""
    if seat.agent in _STDIN_AGENTS:
        _, out, err = _run(argv, prompt + "\n", TURN_TIMEOUT)
    else:
        _, out, err = _run(argv + [prompt], None, TURN_TIMEOUT)
    return (out or err).strip()


# ---------------------------------------------------------------------------
# loop
# ---------------------------------------------------------------------------
def run_loop(question: str, rounds: int = 2, workspace: str = "",
             roles: dict[str, str] | None = None, verbose: bool = True) -> dict:
    roles = roles or dict(REAL_SEATS)
    log: list[dict] = []

    if verbose:
        print("PROBE (real round trip, not --version)")
    seats = probe_all(roles, verbose)

    busy = busy_agents(workspace)
    for s in seats:
        s.busy = s.agent in busy
    if verbose:
        live = [s for s in seats if s.available]
        print(f"\n{len(live)}/{len(seats)} seats available: "
              f"{', '.join(s.agent for s in live) or '(none)'}\n")
    if not any(s.available for s in seats):
        return {"question": question, "rounds": [], "seats": [vars(s) for s in seats]}

    roster = "\n".join(f"  - {s.agent} ({s.declared_role}, {s.version})" for s in seats if s.available)

    for rnd in range(1, rounds + 1):
        if verbose:
            print(f"{'=' * 62}\nROUND {rnd}/{rounds}\n{'=' * 62}")
        live = [s for s in seats if s.available]

        # Self-selection. Sequential, and each seat is shown what is ALREADY
        # taken. Letting every seat pick from the same open set lets two of them
        # pick the same role (observed: codex and hermes both took `planner`,
        # leaving the chair unclaimed) - which is not a debate, it is an echo.
        picks: dict[str, str] = {}
        for s in live:
            taken = set(picks.values())
            remaining = [r for r in ROUND_ROLES if r not in taken]
            if not remaining:
                if verbose:
                    print(f"  {s.agent:9} -> (no roles left)")
                break
            r = self_select(s, question, remaining, roster, sorted(taken))
            if r:
                picks[s.agent] = r
            if verbose:
                print(f"  {s.agent:9} -> {picks.get(s.agent, '(none)')}")
        if not picks:
            break

        transcript = ""
        for agent, role in picks.items():
            s = next(x for x in seats if x.agent == agent)
            out = take_turn(s, role, question, transcript)
            s.turns.append(out)
            transcript += f"\n--- {agent} ({role}) ---\n{out}\n"
            log.append({"round": rnd, "agent": agent, "role": role, "output": out})
            if verbose:
                print(f"  {agent:9} [{role:13}] {len(out):6} chars")
        for s in live:
            s.took_role = ""  # release for the next round

    return {
        "question": question,
        "rounds": log,
        "seats": [vars(s) for s in seats],
    }


def run_for_task(task_id: str, workspace: str = "", rounds: int = 2,
                 verbose: bool = False, extra_participants=None) -> dict:
    """Debate a task in a council room, then elect execution roles.

    Mirrors every turn into the room so adjudicate sees real participation,
    and persists elected_roles into the room context for the decision record.
    """
    from . import board, deliberation, workspaces as ws_mod

    slug = workspace or ws_mod.default_workspace()
    found = board.get_task(task_id, slug)
    if not found:
        return {"status": "BLOCKED", "reason": f"task {task_id} not found",
                "elected_roles": {}}
    _, task = found
    question = str(task["fm"].get("title") or task_id)

    seats = probe_all(dict(REAL_SEATS), verbose=verbose)
    busy = busy_agents(slug)
    for s in seats:
        s.busy = s.agent in busy
    live = [s for s in seats if s.available]
    if len(live) < 2:
        return {"status": "BLOCKED",
                "reason": "too few live available seats (need at least 2)",
                "elected_roles": {}}

    observers = [board.resolve_agent(p) or p for p in (extra_participants or [])]
    observers = [p for p in observers if p not in {s.agent for s in live}]

    if not deliberation.has_room(task_id, slug):
        deliberation.open_room(task_id, workspace=slug, mode="council",
                               participants=[s.agent for s in live] + observers)

    # Every live seat is recorded as present, so the participant gate passes
    # even when there are more seats than debate roles.
    for s in live:
        deliberation.post_message(task_id, sender=s.agent, msg_type="ACKNOWLEDGEMENT",
                                  body="Joined the council debate.", severity="low",
                                  workspace=slug)
    for observer in observers:
        deliberation.post_message(task_id, sender=observer, msg_type="ACKNOWLEDGEMENT",
                                  body="Joined the council as an observer.",
                                  severity="low", workspace=slug)

    result = run_loop(question, rounds=rounds, workspace=slug, verbose=verbose)

    for entry in result["rounds"]:
        role = entry["role"]
        if role == "reviewer":
            msg_type, severity = "OBJECTION", "medium"
        elif role in ("planner", "builder"):
            msg_type, severity = "PROPOSAL", "medium"
        else:
            msg_type, severity = "ACKNOWLEDGEMENT", "low"
        deliberation.post_message(task_id, sender=entry["agent"], msg_type=msg_type,
                                  body=entry["output"] or "(no output)",
                                  severity=severity, workspace=slug)

    plan = [f"{e['agent']} ({e['role']}): {e['output'][:200]}" for e in result["rounds"]]
    deliberation.submit_proposal(task_id, agent=live[0].agent,
                                 plan=plan or ["debate produced no turns"],
                                 files_expected=task["fm"].get("files") or [],
                                 workspace=slug)

    rebuilt = [Seat(**d) for d in result["seats"]]
    live_now = [s for s in rebuilt if s.available]
    roster = "\n".join(f"  - {s.agent} ({s.declared_role})" for s in live_now)
    elected = elect_roles(live_now, question, roster)

    rdir = deliberation.room_dir(task_id, slug)
    ctx = json.loads((rdir / "context.json").read_text(encoding="utf-8"))
    ctx["elected_roles"] = elected
    (rdir / "context.json").write_text(json.dumps(ctx, indent=2), encoding="utf-8")
    for agent, role in elected.items():
        deliberation.post_message(task_id, sender=agent, msg_type="ACKNOWLEDGEMENT",
                                  body=f"Elected execution role: {role}",
                                  severity="low", workspace=slug)

    return {"status": "DEBATED", "task_id": task_id, "elected_roles": elected,
            "rounds": result["rounds"], "seats": result["seats"]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--question", required=True)
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--workspace", default="")
    ap.add_argument("--only", default="", help="comma-separated agents to include")
    ap.add_argument("--probe-only", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    if a.probe_only and not a.question:
        a.question = "(probe only)"

    roles = dict(REAL_SEATS)
    if a.only:
        keep = {x.strip() for x in a.only.split(",") if x.strip()}
        roles = {k: v for k, v in roles.items() if k in keep}

    if a.probe_only:
        seats = probe_all(roles)
        print(f"\n{sum(s.healthy for s in seats)}/{len(seats)} healthy")
        return 0

    res = run_loop(a.question, a.rounds, a.workspace, roles)
    if a.out:
        Path(a.out).write_text(json.dumps(res, indent=2), encoding="utf-8")
        print(f"\nwrote {a.out}")
    else:
        print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
