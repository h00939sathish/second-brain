# Examples of acceptable work

## Acceptable builder handoff

```text
Task: P0.2 Windows evidence gate
Scope: src/trust/witness.py, tests/test_witness_windows.py
Changed: reject agent-readable bootstrap receipts for automatic completion
Validation: python -m unittest tests.test_witness_windows -v — 18 passed
Evidence: receipt R-123; diff commit abc123; test log L-456
Limitations: installed witness service not available locally; integration gate remains blocked
Request: verifier, inspect the receipt rejection path and Windows capability label
```

## Acceptable verifier decision

```text
Decision: pass-with-risk
Scope: matches task; no unrelated files
Behavior: verified with focused and regression tests
Evidence: inspected diff abc123, receipt R-123, log L-456
Risk: clean-machine service installation still untested
Follow-up: create release-gate card before enabling automatic completion
```

## Unacceptable outcomes

- “Tests look good” without the command and result.
- A builder claiming a task is complete without a diff, receipt, or source evidence.
- A verifier copying the builder’s summary without inspecting the underlying change.
- Treating missing OpenSSL, witness service, or credentials as a passing fallback.
- Editing a file without a lease or using another agent’s session.
- Expanding a task because a nearby improvement seemed interesting.
