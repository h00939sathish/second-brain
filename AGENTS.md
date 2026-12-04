# Second Brain — agent integration

Shared memory + task board + coordination for every coding agent on this machine.
Vault: `D:\projects\second-brain`  |  Generated 2026-12-04T14:21:00Z by `brain setup`; do not edit by hand.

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
`python3 D:\projects\second-brain\engine.py <command>`.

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
Your brief prints them as two labelled sections. Detected workspace: `auto-detected from your cwd`.

## MCP (if your agent supports it)

`brain setup` writes the server entry into Claude, Codex, opencode, Gemini/Antigravity,
Qoder and Crush configs automatically, and installs the skill everywhere it is discovered.
The server is `second-brain` and is started with:

```
"D:\\projects\\second-brain\\mcp\\brain_mcp.py"
```

`brain doctor` verifies all of the above end to end.
