# -*- coding: utf-8 -*-
"""Tests for the Windows privileged witness service (W2).

Spec: spec-20261105-8c6903.
Covers:
1. Real pipe round-trip in-process (Windows-only, skipped on Linux with precondition).
2. Caller-cannot-read-the-key test (proves agent cannot access sealed key).
3. Refusal test for out-of-zone cwd/argv and no-evidence flags.
4. Receipt produced by the witness service passes attest.verify().
5. Agent process cannot sign its own evidence under installed trust.
6. 'brain witness install | status | uninstall' CLI contracts.
7. witness_invocation_for("nt") dispatch parity and fail-closed behavior.
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import tests.harness as h  # Redirects vault

from brain import attest, cli, const, evidence, paths, service, witness
from brain.errors import BrainError


class TestWitnessService(unittest.TestCase):
    """W2 Windows witness service test suite."""

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("witness-test")
        self.vault = Path(paths.VAULT).resolve()

    def test_witness_dispatch_on_nt_installed_vs_uninstalled(self):
        """witness_invocation_for("nt") returns invocation when binary exists, None when missing."""
        # When binary is missing:
        with mock.patch("os.path.isfile", return_value=False):
            call = const.witness_invocation_for("nt", ["exec", "--task", "t1"])
            self.assertIsNone(call)

        # When binary is installed on disk:
        fake_binary = str(self.vault / "bin" / "brain-witness.exe")
        with mock.patch("os.path.isfile", return_value=True), \
             mock.patch.object(const, "witness_binary_for", return_value=fake_binary):
            call = const.witness_invocation_for("nt", ["exec", "--task", "t1"])
            self.assertEqual([fake_binary, "exec", "--task", "t1"], call)

    def test_caller_cannot_read_the_key(self):
        """W2 spec sec 1: key container DACL excludes the interactive user; signer_identity_ok() returns False."""
        temp_dir = Path(tempfile.mkdtemp(prefix="sb-key-test-"))
        try:
            key_file = temp_dir / "attest.key"
            key_file.write_bytes(b"dummy private key material")

            if sys.platform == "win32":
                # Apply DACL granting SYSTEM and Administrators only (excluding current user)
                import ctypes
                advapi32 = ctypes.windll.advapi32
                kernel32 = ctypes.windll.kernel32
                p_sd = ctypes.c_void_p()
                sddl = "D:P(A;;FA;;;SY)"  # SYSTEM only
                if advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(p_sd), None):
                    dacl = ctypes.c_void_p()
                    p1, p2 = ctypes.c_int(), ctypes.c_int()
                    advapi32.GetSecurityDescriptorDacl(p_sd, ctypes.byref(p1), ctypes.byref(dacl), ctypes.byref(p2))
                    advapi32.SetNamedSecurityInfoW(str(key_file), 1, 4 | 0x80000000, None, None, dacl, None)
                    kernel32.LocalFree(p_sd)

                    # Now test opening read-write: must raise PermissionError (WinError 5)
                    with self.assertRaises(OSError):
                        fd = os.open(str(key_file), os.O_RDWR)
                        os.close(fd)

            # Assert attest.signer_identity_ok returns False when key is unopenable
            with mock.patch("brain.attest.private_key_path", return_value=key_file):
                self.assertFalse(attest.signer_identity_ok())

        finally:
            if sys.platform == "win32":
                # Restore access for cleanup
                try:
                    import ctypes
                    advapi32 = ctypes.windll.advapi32
                    kernel32 = ctypes.windll.kernel32
                    p_sd = ctypes.c_void_p()
                    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW("D:(A;;FA;;;WD)", 1, ctypes.byref(p_sd), None)
                    dacl = ctypes.c_void_p()
                    p1, p2 = ctypes.c_int(), ctypes.c_int()
                    advapi32.GetSecurityDescriptorDacl(p_sd, ctypes.byref(p1), ctypes.byref(dacl), ctypes.byref(p2))
                    advapi32.SetNamedSecurityInfoW(str(key_file), 1, 4, None, None, dacl, None)
                    kernel32.LocalFree(p_sd)
                except Exception:
                    pass
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_agent_process_cannot_sign_evidence_when_installed(self):
        """Done condition: an agent process cannot sign its own evidence when trust is installed."""
        with mock.patch("brain.attest.installed", return_value=True), \
             mock.patch("brain.attest.signer_identity_ok", return_value=False):
            with self.assertRaises(PermissionError) as ctx:
                attest.sign({"task": "cheat", "command": "echo fake"})
            self.assertIn("privileged witness", str(ctx.exception))

    def test_witness_cli_status(self):
        """'brain witness status' reports mode, key fingerprint, pipe reachability, service state."""
        out = cli.Out(as_json=True)
        args = mock.Mock()
        args.action = "status"
        sink = io.StringIO()
        with mock.patch("sys.stdout", sink):
            code = witness.cmd_witness(args, out, {})
        self.assertEqual(0, code)
        data = json.loads(sink.getvalue())
        self.assertIn("mode", data)
        self.assertIn("key_fingerprint", data)
        self.assertIn("pipe_reachability", data)
        self.assertIn("service_state", data)

    def test_witness_cli_install_refuses_when_not_elevated(self):
        """'brain witness install' requires elevation; says so and prints elevated PS command."""
        out = cli.Out(as_json=False)
        args = mock.Mock()
        args.action = "install"
        with mock.patch("brain.service.is_elevated", return_value=False):
            sink = io.StringIO()
            with mock.patch("sys.stderr", sink):
                code = witness.cmd_witness(args, out, {})
            self.assertEqual(2, code)
            output = sink.getvalue()
            self.assertIn("elevation required", output)
            self.assertIn("install-trust-windows.ps1", output)

    def test_witness_cli_uninstall_refuses_without_anchor(self):
        """'brain witness uninstall' refuses if anchor is missing."""
        out = cli.Out(as_json=False)
        args = mock.Mock()
        args.action = "uninstall"
        with mock.patch("brain.attest.installed", return_value=False):
            with self.assertRaises(BrainError) as ctx:
                witness.cmd_witness(args, out, {})
            self.assertIn("anchor is missing", str(ctx.exception))

    @unittest.skipUnless(sys.platform == "win32",
                         "named pipe witness service is Windows-only (POSIX uses sudo -n brain-witness)")
    def test_real_pipe_round_trip_in_process(self):
        """W2 spec sec 2 & 6: real named pipe round-trip in-process."""
        pipe_name = r"\\.\pipe\test-witness-" + uuid.uuid4().hex[:8]
        stop_event = threading.Event()

        # Start pipe server in background thread
        server_thread = threading.Thread(
            target=service.run_pipe_server,
            kwargs={
                "pipe_name": pipe_name,
                "stop_event": stop_event,
                "vault_dir": self.vault,
            },
            daemon=True,
        )
        server_thread.start()
        time.sleep(0.2)

        try:
            # 1. Ping
            pong = witness.pipe_is_reachable(pipe_name=pipe_name, timeout_ms=1000)
            self.assertTrue(pong, "pipe server did not respond to ping")

            # 2. Exec an allow-listed test command
            req = {
                "action": "exec",
                "task": "t-roundtrip",
                "workspace": self.slug,
                "cwd": str(self.vault),
                "timeout": 30,
                "argv": [sys.executable, "-m", "unittest", "--help"],
            }
            # --help is a no-evidence flag: must be refused
            resp = witness.transact(req, pipe_name=pipe_name, timeout=5.0)
            self.assertEqual("error", resp.get("status"))
            self.assertIn("not evidence", resp.get("error", ""))

            # 3. Exec genuine test command
            req["argv"] = [sys.executable, "-m", "unittest", "discover", "-s", "nonexistent_dir"]
            resp = witness.transact(req, pipe_name=pipe_name, timeout=10.0)
            self.assertEqual("ok", resp.get("status"))
            receipt = resp.get("receipt")
            self.assertIsNotNone(receipt)
            self.assertEqual("t-roundtrip", receipt.get("task_id"))
            self.assertEqual(self.slug, receipt.get("workspace"))
            self.assertIn("attestation", receipt)
            self.assertIn("sig", receipt["attestation"])

            # 4. Verify receipt passes attest.verify()
            ver = attest.verify(receipt)
            self.assertEqual(attest.VERIFIED, ver)

            # 5. Verify transcript intact
            intact, why = evidence.transcript_intact(receipt)
            self.assertTrue(intact, why)

        finally:
            stop_event.set()
            # Unblock pipe listener with a dummy connection
            try:
                witness.transact({"action": "ping"}, pipe_name=pipe_name, timeout=0.2)
            except Exception:
                pass
            server_thread.join(timeout=2.0)

    @unittest.skipUnless(sys.platform == "win32",
                         "named pipe witness service is Windows-only (POSIX uses sudo -n brain-witness)")
    def test_refusal_out_of_zone_cwd_and_argv(self):
        """W2 spec sec 2 & 6: refusal of out-of-zone cwd and non-allowlisted argv."""
        pipe_name = r"\\.\pipe\test-witness-refusal-" + uuid.uuid4().hex[:8]
        stop_event = threading.Event()

        server_thread = threading.Thread(
            target=service.run_pipe_server,
            kwargs={
                "pipe_name": pipe_name,
                "stop_event": stop_event,
                "vault_dir": self.vault,
            },
            daemon=True,
        )
        server_thread.start()
        time.sleep(0.2)

        try:
            # Out-of-zone cwd (C:\Windows)
            req = {
                "action": "exec",
                "task": "t-zone",
                "workspace": self.slug,
                "cwd": r"C:\Windows",
                "timeout": 10,
                "argv": [sys.executable, "-m", "unittest"],
            }
            resp = witness.transact(req, pipe_name=pipe_name, timeout=5.0)
            self.assertEqual("error", resp.get("status"))
            self.assertIn("inside the allow-listed vault", resp.get("error", ""))

            # Non-allowlisted command
            req["cwd"] = str(self.vault)
            req["argv"] = ["cmd.exe", "/c", "echo", "evil"]
            resp = witness.transact(req, pipe_name=pipe_name, timeout=5.0)
            self.assertEqual("error", resp.get("status"))
            self.assertIn("not an allow-listed command", resp.get("error", ""))

        finally:
            stop_event.set()
            try:
                witness.transact({"action": "ping"}, pipe_name=pipe_name, timeout=0.2)
            except Exception:
                pass
            server_thread.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
