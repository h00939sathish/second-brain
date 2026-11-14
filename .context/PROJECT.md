# Second Brain project context

## Goal

Build a dependable coordination and evidence layer for multiple coding agents working in one repository. The primary user workflow is:

> assign an agent → isolate workspace/files → execute → observe → verify evidence → review → preserve knowledge

## Current phase

Stabilization and productization. Prioritize the trust boundary, a repeatable test baseline, canonical runtime state, and a focused Mission Control UI. Do not expand dashboard breadth until the core workflow is reliable.

## Product pillars

- Workspace isolation and file leases.
- Explicit task/session state and dependency ordering.
- Independent evidence and provenance.
- Review gates that do not trust agent self-report alone.
- Shared knowledge with revalidation when dependencies change.
- Capability-aware UX that distinguishes available, unavailable, and coordination-only states.

## Non-goals for the current phase

- An always-on autonomous swarm with no review boundaries.
- Decorative controls for infrastructure the backend does not operate.
- Automatic completion from bootstrap or agent-readable receipts.
- A full replacement of all interfaces before one canonical application service path exists.
- Adding new providers or integrations without tests and a clear user decision they improve.

## Success outcome

A user can assign one task, watch one agent work in an isolated scope, inspect logs and changes, verify independent evidence, approve or reject the result, and recover the resulting knowledge in a later session.
