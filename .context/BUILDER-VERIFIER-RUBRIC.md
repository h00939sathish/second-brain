# Builder / verifier executable rubric

Use this file on every implementation task that can affect repository behavior, trust, data, or user-visible state.

## 1. Task record

```yaml
status: planning # planning | running | review | done | blocked
card_id: ""
session_id: ""
owner_seat: ""
verifier_seat: ""
objective: ""
in_scope: []
out_of_scope: []
dependencies: []
leased_files: []
required_capabilities: []
```

## 2. Builder preflight

The builder must complete every item before editing:

- [ ] Read the task card and applicable `AGENTS.md`/`.context/` files.
- [ ] Confirm the objective, scope, dependencies, and out-of-scope items.
- [ ] Open a Second Brain session under the builder’s own seat.
- [ ] Lease every file that may be modified.
- [ ] Identify required capabilities and mark unavailable ones as blocked.
- [ ] Write the intended validation commands before implementation.

If any preflight item fails, set the task to `blocked` or return it to planning.

## 3. Builder implementation

- [ ] Make the smallest change that satisfies the objective.
- [ ] Preserve public contracts unless the card explicitly authorizes a change.
- [ ] Add or update regression tests for changed behavior.
- [ ] Do not weaken authorization, leases, evidence validation, or review gates.
- [ ] Keep generated files and unrelated cleanup out of the change.
- [ ] Record important findings with `brain post`.

## 4. Builder handoff

The builder must submit this exact structure in the task handoff:

```yaml
result: complete | partial | blocked
summary: ""
files_changed: []
commands_run:
  - command: ""
    result: ""
evidence:
  - type: test | receipt | diff | log | source | screenshot
    id_or_path: ""
known_limitations: []
security_or_trust_impact: none | reviewed | follow-up-required
follow_up_cards: []
review_request: ""
```

A builder must not set `result: complete` when required validation was skipped or when a capability was unavailable.

## 5. Verifier preflight

- [ ] Open a separate verifier session under the verifier’s own seat.
- [ ] Confirm the builder’s session and file scope.
- [ ] Read the task card, builder handoff, diff, and evidence directly.
- [ ] Check that the builder did not modify files outside the lease.
- [ ] Identify the exact acceptance gates that apply.

## 6. Verifier checks

### Scope and behavior

- [ ] The implementation matches the objective.
- [ ] Out-of-scope behavior was not introduced.
- [ ] Public interfaces and state transitions remain coherent.
- [ ] Error, empty, stale, unavailable, and recovery states are handled.

### Tests and portability

- [ ] Focused tests pass.
- [ ] Relevant regression tests pass.
- [ ] Test commands and results are reproducible.
- [ ] Windows/POSIX assumptions are explicit and appropriate.
- [ ] No test passes only because a missing dependency was silently bypassed.

### Trust and provenance

- [ ] Evidence comes from the underlying change, not only the builder narrative.
- [ ] Claims and receipts identify source paths, commits, logs, or test output.
- [ ] Agent-readable or bootstrap evidence is not treated as independently trusted.
- [ ] Authorization, lease enforcement, and review gates are not weakened.
- [ ] Capability limitations are visible and accurately classified.

### Maintainability and UX

- [ ] The change follows local architecture and naming conventions.
- [ ] New complexity is justified by the task objective.
- [ ] User-visible controls reflect actual backend capabilities.
- [ ] Documentation or context is updated when behavior or contracts change.

## 7. Verifier decision

```yaml
decision: pass | pass-with-risk | repair-required | blocked
reason: ""
gates:
  scope: pass
  lease: pass
  behavior: pass
  regression: pass
  verification: pass
  provenance: pass
  trust: pass
  portability: pass
  handoff: pass
observed_capabilities: []
risks: []
required_repairs: []
follow_up_cards: []
reviewer_session_id: ""
```

Only `pass` may satisfy a trusted completion gate. `pass-with-risk` requires an explicit risk owner and follow-up card. `repair-required` returns the task to the builder. `blocked` records the missing capability or dependency and does not count as failure of the implementation itself.

## 8. Completion rule

The coordinator may move a task to `done` only when:

1. The verifier decision is `pass`.
2. The builder and verifier sessions are recorded.
3. Exact validation results and evidence references are attached.
4. All required follow-up cards are created.
5. No unresolved trust or provenance warning is being treated as a pass.
