#!/usr/bin/env python3
"""T3 Code project hooks — one brain session per thread working tree.

`t3.json` runs `start` when a thread's worktree appears and `settle` after each turn.
Identity is the working tree unless `$BRAIN_AGENT` already says who you are, so two T3
threads in two worktrees hold two sessions and neither inherits the other's clearance.
The session is never closed here: a settle is a heartbeat, and `brain sweep` closes a
session that stops breathing. Files are leased by the agent itself, not by this hook.

  python scripts/t3_hook.py start     # runOnWorktreeCreate
  python scripts/t3_hook.py settle    # runOnSettle
"""

import hashlib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from brain import board, coordination, vcs, workspaces as ws_mod  # noqa: E402


def tree() -> str:
    return (vcs.toplevel() or os.getcwd()).replace("\\", "/")


def agent_for(worktree: str) -> str:
    label = "".join(c if c.isalnum() else "-" for c in Path(worktree).name.lower())
    digest = hashlib.sha256(worktree.encode()).hexdigest()[:6]
    return f"t3-{(label.strip('-') or 'tree')[:20]}-{digest}"


def mine(agent: str, worktree: str, slug: str):
    for session in coordination.list_sessions(workspace=slug, active_only=True):
        fm = session["fm"]
        if str(fm.get("agent") or "") == agent and str(fm.get("worktree") or "") == worktree:
            return session
    return None


def main(argv) -> int:
    action = (argv[1] if len(argv) > 1 else "start").strip().lower()
    worktree = tree()
    slug = ws_mod.detect()
    agent = board.seat() or agent_for(worktree)
    session = mine(agent, worktree, slug)
    if session is None:
        opened = coordination.start(agent=agent, workspace=slug,
                                    project=os.environ.get("BRAIN_PROJECT", ""),
                                    task=f"T3 Code thread in {Path(worktree).name}",
                                    worktree=worktree)
        print(f"[brain-t3] session {opened['id']} opened for {agent} in {slug}")
        return 0
    if action == "settle":
        coordination.update(session["id"], progress="T3 turn settled",
                            workspace=session["workspace"])
        print(f"[brain-t3] session {session['id']} heartbeat")
        return 0
    print(f"[brain-t3] session {session['id']} already open for {agent}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception as exc:  # a hook that fails silently swaps a lease for a mystery
        print(f"[brain-t3] {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
