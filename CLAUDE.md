# CLAUDE.md

Claude Code must read the repository-wide `AGENTS.md` first. It is the tool-agnostic contract for every agent. Then load the applicable `.context/` manifests and the active Second Brain task card.

## Claude-specific requirements

1. Open a Second Brain session before the first write:
   `brain start --agent claude --task "<task>" --files "path/a,path/b"`
2. Do not edit another agent’s leased files. Do not impersonate another seat.
3. Use the builder/verifier workflow in `.context/BUILDER-VERIFIER-RUBRIC.md`.
4. Record durable facts with `brain claim "<text>" --source <path-or-receipt>`.
5. End the session with exact validation results and an explicit handoff:
   `brain end <session-id> --summary "..." --test-status "..."`

## Repository checks

```text
python -m unittest discover -s tests -t .
npm run lint
npm run build
python engine.py doctor
```

Run only the checks relevant to the task, but always report the exact command and result. If a required tool or service is unavailable, mark the task `blocked` or `coordination-only`; do not silently substitute weaker evidence.
