import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
import tests.harness as h

sys.path.insert(0, str(ROOT / "mcp"))
try:
    import brain_mcp
except ImportError:  # MCP SDK lives in mcp/.venv
    brain_mcp = None


@unittest.skipIf(brain_mcp is None, "mcp SDK not importable in this interpreter")
class DispatchToolsDoNotHoldVaultLock(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("mcp-lock")

    def _peer_can_take_lock_during(self, handler, patch_target, **kwargs):
        acquired = []

        def peer():
            try:
                with brain_mcp.lock(timeout=0.2, command="mcp-lock-test",
                                    workspace=self.slug):
                    acquired.append(True)
            except TimeoutError:
                acquired.append(False)

        def fake_handler(*_args, **_kwargs):
            thread = threading.Thread(target=peer)
            thread.start()
            thread.join(timeout=1)
            self.assertFalse(thread.is_alive(), "peer lock check did not finish")
            if handler is brain_mcp.cli.cmd_dispatch:
                return {"ok": True, "task_id": "test-task", "agent": "opencode",
                        "mode": "background", "session_id": "test-session"}
            return {"ok": True, "action": "idle", "detail": "board is clear"}

        with mock.patch(patch_target, fake_handler):
            brain_mcp._run(handler, workspace=self.slug, id="test-task", agent="opencode")
        self.assertEqual(acquired, [True], "MCP kept the vault lock across child startup")

    def test_dispatch_does_not_hold_outer_lock_while_child_starts(self):
        self._peer_can_take_lock_during(
            brain_mcp.cli.cmd_dispatch,
            "brain_mcp.cli.dispatch.dispatch",
        )

    def test_auto_cycle_does_not_hold_outer_lock_while_child_starts(self):
        self._peer_can_take_lock_during(
            brain_mcp.cli.cmd_auto_cycle,
            "brain_mcp.cli.daemon.auto_cycle",
        )

    def test_claim_tool_supplies_active_status_to_cli(self):
        result = brain_mcp.brain_claim(
            "Interactive agents may write without self-session",
            source="tests/test_mcp_lock_scope.py",
            workspace=self.slug,
        )
        self.assertIn("written to workspace", result)
        claims = brain_mcp.store.all_records("claims", [self.slug])
        self.assertTrue(any(
            "Interactive agents may write without self-session" in claim.get("body", "")
            for claim in claims
        ))


if __name__ == "__main__":
    unittest.main()
