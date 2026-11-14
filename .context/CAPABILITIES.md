# Capability and trust states

Agents and UI surfaces must expose capability state instead of implying that every action is available.

## States

- `available`: the capability is configured and verified for this session.
- `degraded`: the capability works with a documented limitation; trusted completion may require review.
- `coordination-only`: tasks, leases, logs, and planning work, but evidence-based automatic completion is disabled.
- `blocked`: a required dependency, authorization, tool, or environment is unavailable.
- `unknown`: capability discovery has not completed; do not assume availability.

## Important capabilities

- `workspace_access`
- `file_lease`
- `agent_dispatch`
- `trusted_witness`
- `receipt_signing`
- `receipt_verification`
- `test_execution`
- `event_stream`
- `reconnect_hydration`
- `export_import`

## Rules

- A missing trusted witness must not silently become trusted local signing.
- A UI control is shown as enabled only when the backend reports the required capability.
- Every degraded or blocked state includes a reason and a recovery action.
- Verifiers record the capability state observed during validation.
