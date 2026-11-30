import sys
import unittest
from pathlib import Path
from unittest import mock

import tests.harness as h  # noqa: F401  (redirects the vault before brain_mcp imports it)

ROOT = Path(__file__).resolve().parents[1]

try:
    sys.path.insert(0, str(ROOT / "mcp"))
    import brain_mcp
except ImportError:  # mcp SDK lives in mcp/.venv
    brain_mcp = None


@unittest.skipIf(brain_mcp is None, "mcp SDK not importable in this interpreter")
class WaitDoesNotHoldVaultLock(unittest.TestCase):
    def test_peer_can_take_lock_while_wait_blocks(self):
        from brain.paths import FileLock

        seen = {}

        def fake_wait_for_notes(**_kwargs):
            try:
                with FileLock(brain_mcp.lock().path, timeout=1):
                    seen["peer_acquired"] = True
            except TimeoutError:
                seen["peer_acquired"] = False
            return []

        with mock.patch.object(brain_mcp.cli.coordination, "wait_for_notes",
                               fake_wait_for_notes):
            brain_mcp._run(brain_mcp.cli.cmd_wait, timeout=1)

        self.assertTrue(seen.get("peer_acquired"),
                        "brain_wait held the vault lock while blocking")


if __name__ == "__main__":
    unittest.main()
