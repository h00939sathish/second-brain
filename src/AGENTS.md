# Frontend and Mission Control work

Read the repository `AGENTS.md` and `.context/` manifests first.

Build from canonical backend projections; do not invent state the backend cannot prove. Prefer read-only projections before mutation controls. Represent loading, empty, stale, unavailable, blocked, and error states explicitly.

Show capability and evidence provenance near actions that depend on them. Keep the primary loop visible: task, agent, workspace, session, logs, evidence, and review.

Avoid decorative panels or controls without a backed capability and acceptance test. Add focused UI tests for state transitions and accessibility where the toolchain supports them.
