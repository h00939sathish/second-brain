# Second Brain — repository agent contract

This repository is a coordination and evidence system for coding agents. The goal is not merely to run multiple agents; it is to make their work isolated, observable, verifiable, and reusable.

## Instruction precedence

Apply instructions in this order:

1. System and platform rules.
2. The active Second Brain task card, including owner, dependencies, scope, and acceptance criteria.
3. The nearest applicable directory-level `AGENTS.md`.
4. This repository-level `AGENTS.md`.
5. The assigned role instructions and `.context/` manifests.

More-specific instructions may refine a general rule, but must not weaken safety, lease, provenance, or evidence requirements.

## Start and finish protocol

Before the first write, identify yourself and open a leased session:

```text
brain whoami
brain start --agent <seat> --task "<concise task>" --files "path/a,path/b"
```

During work:

```text
brain status
brain post "<finding or blocker for other agents>"
brain claim "<durable fact>" --source <path-or-receipt>
```

Before finishing, verify the result and hand it off explicitly:

```text
brain end <session-id> --summary "<what changed and what remains>" --test-status "<exact commands and results>"
```

Never claim completion without evidence. A task moves through `backlog -> planning -> running -> review -> done`; `done` requires a finished session with test evidence or an explicit handoff.

## Lease and workspace rules

- Lease every file you may write before editing it.
- Treat a lease conflict as a coordination issue; do not bypass it by editing, copying over, or using a hidden path.
- Keep work scoped to the detected workspace unless the task explicitly names another workspace.
- Do not impersonate another agent seat to claim work, create receipts, or close a card.
- Keep generated artifacts, logs, and temporary outputs out of the source tree unless the task requires them.

## Product and trust rules

- Preserve the core loop: assign -> isolate -> execute -> observe -> verify -> review -> preserve.
- Agents may propose actions; deterministic application services and review gates decide whether actions are allowed.
- Bootstrap or agent-readable evidence is never sufficient for trusted automatic completion.
- Every durable claim must include provenance: source path, commit, test receipt, event, URL, or document passage.
- If a trusted witness or required capability is unavailable, report `coordination-only` or `blocked`; do not silently downgrade the trust boundary.
- Separate builder output from verifier judgment. A verifier must inspect underlying changes and evidence, not merely restate the builder report.

## Scope discipline

Before implementation, state:

- In scope and explicitly out of scope.
- Files and interfaces that may change.
- Dependencies and blockers.
- Acceptance checks and required evidence.

Do not add speculative UI controls or new integrations without a backed capability and a user decision they improve. Prefer a small reliable vertical slice over broad, partially connected surfaces.

## Builder handoff

Every builder handoff must include:

- Summary of changes and files touched.
- Tests/checks run with exact results.
- Evidence or receipt identifiers.
- Known limitations and unverified assumptions.
- Follow-up work or requested reviewer action.

Use `.context/BUILDER-VERIFIER-RUBRIC.md` for the executable checklist.

## Verifier responsibilities

The verifier is independent from the builder’s conclusion. It must check scope, diff, tests, provenance, security/trust implications, platform behavior, and regression risk. It may return `pass`, `pass-with-risk`, `repair-required`, or `blocked`; only `pass` satisfies a trusted completion gate.

## Role separation

Role-specific instructions belong in task cards, role files, or task-local manifests:

- **Planner:** decompose goals, dependencies, risks, and acceptance criteria.
- **Builder:** implement only the leased scope and produce evidence.
- **Tester:** reproduce failures, classify them, and add regression coverage.
- **Verifier/reviewer:** independently inspect changes and evidence.
- **Releaser:** confirm gates, rollback, packaging, and known limitations.

Do not put changing assignments, agent names, current status, or one-off decisions in this file. Store those in Second Brain cards, handoffs, and claims.

## Compatibility files

`CLAUDE.md` is a client-specific compatibility layer. It may add Claude-specific commands, but it must not contradict this contract. Other clients should use their own thin compatibility file and read this document first.
