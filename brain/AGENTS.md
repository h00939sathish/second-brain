# Backend and coordination work

Read the repository `AGENTS.md` and `.context/` manifests first.

Keep domain behavior in shared application services; CLI, HTTP, and MCP should remain thin interfaces. Preserve actor resolution, authorization, leases, event emission, receipt sealing, and verification invariants.

Add regression tests for every trust, state-machine, portability, or authorization change. Use `Path` and explicit UTF-8 encoding; do not assume POSIX commands on Windows. Treat missing witness, signing, or verification capabilities as explicit states.

Include source paths, test output, and receipt IDs in handoffs.
