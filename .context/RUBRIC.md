# Project acceptance rubric

A task is trusted only when every applicable gate passes. A skipped gate must be marked `not-applicable` with a reason; it must never be silently omitted.

## Required gates

1. **Scope:** The change matches the task card and does not include unapproved cleanup or feature expansion.
2. **Lease:** Every modified file was leased by the active session.
3. **Behavior:** The requested behavior works through the intended public interface.
4. **Regression:** Relevant existing behavior remains intact.
5. **Verification:** Tests or checks were run in the supported environment and exact results are recorded.
6. **Provenance:** Claims, receipts, screenshots, logs, commits, or source paths identify the evidence.
7. **Trust:** The result does not weaken authorization, lease enforcement, evidence validation, or review gates.
8. **Portability:** Platform-specific assumptions are explicit and tested, especially Windows versus POSIX behavior.
9. **Handoff:** The next action, known limitations, and reviewer request are written clearly.

## Decision values

- `pass`: all applicable gates pass with sufficient evidence.
- `pass-with-risk`: usable but requires an explicit risk owner and follow-up card; not sufficient for trusted automatic completion.
- `repair-required`: a concrete defect or missing gate must be fixed before review can pass.
- `blocked`: required capability, environment, dependency, or authorization is unavailable.

## Minimum evidence

A trusted completion needs the task ID, session ID, files changed, exact validation commands and results, and evidence references. A builder summary without underlying evidence is insufficient.
