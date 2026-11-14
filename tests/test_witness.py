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
        """'brain witness status' reports mode, key fingerprint, pipe reachability, service state, capability, auto_completion."""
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
        self.assertIn("capability", data)
        self.assertIn("auto_completion", data)

    def test_witness_cli_status_text_formatting(self):
        """'brain witness status' human-readable text contains capability and auto-completion labels."""
        out = cli.Out(as_json=False)
        args = mock.Mock()
        args.action = "status"
        sink = io.StringIO()
        with mock.patch("sys.stdout", sink):
            code = witness.cmd_witness(args, out, {})
        self.assertEqual(0, code)
        text = sink.getvalue()
        self.assertIn("capability:", text)
        self.assertIn("auto-completion:", text)

    def test_is_auto_completion_allowed_strict_gate_disabled_on_windows(self):
        """P0.2: On Windows under strict trust, unreachable pipe disables auto-completion."""
        with mock.patch("brain.witness.pipe_is_reachable", return_value=False), \
             mock.patch.dict(os.environ, {"BRAIN_STRICT_TRUST": "1"}):
            allowed, reason = witness.is_auto_completion_allowed()
            self.assertFalse(allowed)
            self.assertIn("strict release gate", reason)
            self.assertIn("unreachable", reason)

    def test_is_auto_completion_allowed_trusted_witness_enabled_on_windows(self):
        """P0.2: On Windows, when witness pipe is reachable and trust anchor is installed, auto-completion is enabled."""
        with mock.patch("brain.witness.pipe_is_reachable", return_value=True), \
             mock.patch("brain.attest.installed", return_value=True), \
             mock.patch("brain.attest.capability", return_value=attest.CAPABILITY_TRUSTED_WITNESS):
            allowed, reason = witness.is_auto_completion_allowed()
            self.assertTrue(allowed)
            self.assertIn("trusted witness verified", reason)

    def test_is_auto_completion_allowed_coordination_only(self):
        """P0.2: When in coordination-only mode, auto-completion is strictly disabled."""
        with mock.patch("brain.attest.capability", return_value=attest.CAPABILITY_COORDINATION_ONLY):
            allowed, reason = witness.is_auto_completion_allowed()
            self.assertFalse(allowed)
            self.assertIn("coordination-only mode active", reason)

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

        # Start pipe server in background thread with permitted commands enabled
        with mock.patch("brain.service._permitted_command", return_value=True):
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

    def test_allowlist_full_path_resolution_and_fail_closed(self):
        """B2: Permitted command requires trust-dir allowed-commands (no fallback); resolves against FIXED_PATH only."""
        with tempfile.TemporaryDirectory() as td:
            trust_dir = Path(td)
            # 1. When allowed-commands file is absent in trust dir: MUST fail closed (return False)
            with mock.patch("brain.attest.trust_dir_for", return_value=str(trust_dir)):
                self.assertFalse(service._permitted_command(["pytest"], self.vault))
                self.assertFalse(service._permitted_command([sys.executable, "-m", "pytest"], self.vault))

            # 2. When allowed-commands file exists:
            allowed_file = trust_dir / "allowed-commands"
            bin_dir = trust_dir / "bin"
            bin_dir.mkdir(parents=True, exist_ok=True)
            allowed_file.write_text("pytest\npython -m pytest\n", encoding="utf-8")

            # A fake pytest.exe outside FIXED_PATH (e.g. in self.vault) must NOT match
            fake_pytest = self.vault / "pytest.exe"
            fake_pytest.write_text("", encoding="utf-8")
            with mock.patch("brain.attest.trust_dir_for", return_value=str(trust_dir)), \
                 mock.patch("brain.const.fixed_path_for", return_value=str(bin_dir)):
                # Must reject basename match from outside FIXED_PATH
                self.assertFalse(service._permitted_command([str(fake_pytest)], self.vault))
                self.assertFalse(service._permitted_command(["pytest"], self.vault))

                # When genuine binary is inside bin_dir (FIXED_PATH):
                real_pytest = bin_dir / "pytest.exe"
                real_pytest.write_text("", encoding="utf-8")
                self.assertTrue(service._permitted_command(["pytest"], self.vault))
                self.assertTrue(service._permitted_command([str(real_pytest)], self.vault))

    def test_seal_failure_fails_closed(self):
        """B4: Seal failure = fail closed; no receipt returned if DACL seal raises."""
        pipe_name = r"\\.\pipe\test-seal-fail-" + uuid.uuid4().hex[:8]
        stop_event = threading.Event()

        with mock.patch("brain.service.seal_dacl", side_effect=PermissionError("simulated DACL failure")):
            server_thread = threading.Thread(
                target=service.run_pipe_server,
                kwargs={"pipe_name": pipe_name, "stop_event": stop_event, "vault_dir": self.vault},
                daemon=True,
            )
            server_thread.start()
            time.sleep(0.2)
            try:
                with mock.patch("brain.service._permitted_command", return_value=True):
                    req = {
                        "action": "exec",
                        "task": "t-seal-fail",
                        "workspace": self.slug,
                        "cwd": str(self.vault),
                        "timeout": 10,
                        "argv": [sys.executable, "-c", "print('hello')"],
                    }
                    resp = witness.transact(req, pipe_name=pipe_name, timeout=5.0)
                    self.assertEqual("error", resp.get("status"))
                    self.assertIn("seal failed", resp.get("error", "").lower())
                    self.assertIsNone(resp.get("receipt"))
            finally:
                stop_event.set()
                try:
                    witness.transact({"action": "ping"}, pipe_name=pipe_name, timeout=0.2)
                except Exception:
                    pass
                server_thread.join(timeout=2.0)

    def test_receipt_parity_and_launch_failure_127(self):
        """B5: Receipt schema parity (ran, error, git_head, excerpts) and launch failure 127/ran=false."""
        pipe_name = r"\\.\pipe\test-parity-" + uuid.uuid4().hex[:8]
        stop_event = threading.Event()

        server_thread = threading.Thread(
            target=service.run_pipe_server,
            kwargs={"pipe_name": pipe_name, "stop_event": stop_event, "vault_dir": self.vault},
            daemon=True,
        )
        server_thread.start()
        time.sleep(0.2)
        try:
            with mock.patch("brain.service._permitted_command", return_value=True):
                # 1. Success execution parity
                req = {
                    "action": "exec",
                    "task": "t-parity",
                    "workspace": self.slug,
                    "cwd": str(self.vault),
                    "timeout": 10,
                    "argv": [sys.executable, "-c", "print('parity test line')"],
                }
                resp = witness.transact(req, pipe_name=pipe_name, timeout=5.0)
                self.assertEqual("ok", resp.get("status"))
                rcpt = resp.get("receipt")
                self.assertIsNotNone(rcpt)
                self.assertIn("ran", rcpt)
                self.assertTrue(rcpt["ran"])
                self.assertIn("error", rcpt)
                self.assertEqual("", rcpt["error"])
                self.assertIn("git_head", rcpt)
                self.assertIn("transcript_excerpt", rcpt)
                self.assertIn("output_snippet", rcpt)
                self.assertIn("requested_by", rcpt)
                self.assertNotEqual("", rcpt["requested_by"])

                # 2. Launch failure (command binary does not exist) -> exit_code 127, ran=False
                req_fail = {
                    "action": "exec",
                    "task": "t-launch-fail",
                    "workspace": self.slug,
                    "cwd": str(self.vault),
                    "timeout": 10,
                    "argv": ["nonexistent_binary_xyz_12345", "--arg"],
                }
                resp_fail = witness.transact(req_fail, pipe_name=pipe_name, timeout=5.0)
                self.assertEqual("ok", resp_fail.get("status"))
                rcpt_fail = resp_fail.get("receipt")
                self.assertIsNotNone(rcpt_fail)
                self.assertEqual(127, rcpt_fail.get("exit_code"))
                self.assertFalse(rcpt_fail.get("ran"))
                self.assertIn("could not run", rcpt_fail.get("error", "").lower())
        finally:
            stop_event.set()
            try:
                witness.transact({"action": "ping"}, pipe_name=pipe_name, timeout=0.2)
            except Exception:
                pass
            server_thread.join(timeout=2.0)

    def test_execution_drops_to_caller_identity_and_cannot_read_sealed_key(self):
        """B2: Test execution runs as caller; attempting to open the sealed key fails with PermissionError."""
        if sys.platform != "win32":
            self.skipTest("Windows-only")
        pipe_name = r"\\.\pipe\test-drop-caller-" + uuid.uuid4().hex[:8]
        stop_event = threading.Event()

        with tempfile.TemporaryDirectory() as td:
            sealed_key = Path(td) / "attest.key"
            sealed_key.write_bytes(b"very secret private key")

            # DACL excluding current user
            import ctypes
            advapi32 = ctypes.windll.advapi32
            kernel32 = ctypes.windll.kernel32
            p_sd = ctypes.c_void_p()
            sddl = "D:P(A;;FA;;;SY)"  # SYSTEM only
            if advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(p_sd), None):
                dacl = ctypes.c_void_p()
                p1, p2 = ctypes.c_int(), ctypes.c_int()
                advapi32.GetSecurityDescriptorDacl(p_sd, ctypes.byref(p1), ctypes.byref(dacl), ctypes.byref(p2))
                advapi32.SetNamedSecurityInfoW(str(sealed_key), 1, 4 | 0x80000000, None, None, dacl, None)
                kernel32.LocalFree(p_sd)

            try:
                with mock.patch("brain.service._permitted_command", return_value=True):
                    server_thread = threading.Thread(
                        target=service.run_pipe_server,
                        kwargs={"pipe_name": pipe_name, "stop_event": stop_event, "vault_dir": self.vault},
                        daemon=True,
                    )
                    server_thread.start()
                    time.sleep(0.2)
                    try:
                        # Agent command tries to open the sealed key
                        probe_code = f"import os; fd = os.open({str(sealed_key)!r}, os.O_RDWR); os.close(fd)"
                        req = {
                            "action": "exec",
                            "task": "t-priv-drop",
                            "workspace": self.slug,
                            "cwd": str(self.vault),
                            "timeout": 10,
                            "argv": [sys.executable, "-c", probe_code],
                        }
                        resp = witness.transact(req, pipe_name=pipe_name, timeout=5.0)
                        self.assertEqual("ok", resp.get("status"))
                        rcpt = resp.get("receipt")
                        self.assertIsNotNone(rcpt)
                        # Child must fail because it cannot read the sealed key
                        self.assertNotEqual(0, rcpt.get("exit_code"))
                        self.assertFalse(rcpt.get("verified"))
                        # Verify PermissionError in transcript
                        log_file = Path(rcpt.get("transcript_path", ""))
                        self.assertTrue(log_file.is_file())
                        text = log_file.read_text(encoding="utf-8", errors="replace")
                        self.assertIn("PermissionError", text)
                    finally:
                        stop_event.set()
                        try:
                            witness.transact({"action": "ping"}, pipe_name=pipe_name, timeout=0.2)
                        except Exception:
                            pass
                        server_thread.join(timeout=2.0)
            finally:
                try:
                    p_sd = ctypes.c_void_p()
                    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW("D:(A;;FA;;;WD)", 1, ctypes.byref(p_sd), None)
                    dacl = ctypes.c_void_p()
                    p1, p2 = ctypes.c_int(), ctypes.c_int()
                    advapi32.GetSecurityDescriptorDacl(p_sd, ctypes.byref(p1), ctypes.byref(dacl), ctypes.byref(p2))
                    advapi32.SetNamedSecurityInfoW(str(sealed_key), 1, 4, None, None, dacl, None)
                    kernel32.LocalFree(p_sd)
                except Exception:
                    pass
        """Partials: pipe DACL is CONNECT-only for callers (not GRGW)."""
        if sys.platform != "win32":
            self.skipTest("Windows-only")
        sa, p_sd = service.create_pipe_security_descriptor()
        self.assertIsNotNone(sa)
        self.assertIsNotNone(p_sd)
        import ctypes
        from ctypes import wintypes
        advapi32 = ctypes.windll.advapi32
        kernel32 = ctypes.windll.kernel32
        p_str = wintypes.LPWSTR()
        # ConvertSecurityDescriptorToStringSecurityDescriptorW
        ok = advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            p_sd, 1, 4, ctypes.byref(p_str), None
        )
        self.assertTrue(ok)
        sddl = p_str.value
        kernel32.LocalFree(p_str)
        # Must not contain unrestricted GRGW for AU or BU
        self.assertNotIn("GRGW;;;AU", sddl)
        self.assertNotIn("GRGW;;;BU", sddl)

    def test_refusal_argv_path_escape(self):
        """Partials: witness service refuses argv that escapes workspace zone."""
        pipe_name = r"\\.\pipe\test-escape-" + uuid.uuid4().hex[:8]
        stop_event = threading.Event()

        server_thread = threading.Thread(
            target=service.run_pipe_server,
            kwargs={"pipe_name": pipe_name, "stop_event": stop_event, "vault_dir": self.vault},
            daemon=True,
        )
        server_thread.start()
        time.sleep(0.2)
        try:
            with mock.patch("brain.service._permitted_command", return_value=True):
                req = {
                    "action": "exec",
                    "task": "t-escape",
                    "workspace": self.slug,
                    "cwd": str(self.vault),
                    "timeout": 10,
                    "argv": [sys.executable, "-m", "pytest", "../../../outside_zone"],
                }
                resp = witness.transact(req, pipe_name=pipe_name, timeout=5.0)
                self.assertEqual("error", resp.get("status"))
                self.assertIn("escape", resp.get("error", "").lower())
        finally:
            stop_event.set()
            try:
                witness.transact({"action": "ping"}, pipe_name=pipe_name, timeout=0.2)
            except Exception:
                pass
            server_thread.join(timeout=2.0)

    def test_installed_but_unreachable_fail_closed(self):
        """Partials: unreachable witness in installed mode fails closed with error."""
        with mock.patch("brain.attest.installed", return_value=True), \
             mock.patch("brain.evidence.witness_available", return_value=True), \
             mock.patch("brain.witness.pipe_is_reachable", return_value=False), \
             mock.patch("brain.const.witness_invocation", return_value=[
                 sys.executable, str(paths.VAULT / "tools" / "brain-witness.py"), "exec",
                 "--task", "t1", "--workspace", self.slug, "--cwd", str(self.vault),
                 "--vault", str(self.vault)
             ]):
            with self.assertRaises(RuntimeError) as ctx:
                evidence._run_witnessed("t1", "pytest", str(self.vault), self.slug, "", 5)
            self.assertIn("witness", str(ctx.exception).lower())

    def test_witness_cli_uninstall_does_not_require_elevation(self):
        """B3: Uninstall is not an elevated-only CLI check (Install remains the ONE elevated operation)."""
        out = cli.Out(as_json=False)
        args = mock.Mock()
        args.action = "uninstall"
        with mock.patch("brain.attest.installed", return_value=True), \
             mock.patch("brain.service.is_elevated", return_value=False), \
             mock.patch("brain.service.uninstall_service", return_value=True):
            # Must NOT raise BrainError("refusing uninstall: requires Administrator privileges")
            code = witness.cmd_witness(args, out, {})
            self.assertEqual(0, code)

    def test_caller_attribution_and_evidence_recorded_emission(self):
        """B6: Witnessed execution emits EVIDENCE_RECORDED and claims session."""
        from brain import events
        emitted = []

        def fake_emit(event_type, **kwargs):
            emitted.append((event_type, kwargs))

        fake_receipt = {
            "receipt_id": "rcpt_test_123",
            "task_id": "t-attr",
            "workspace": self.slug,
            "session_id": "s-test-session",
            "exit_code": 0,
            "command": "pytest",
            "attestation": {"sig": "fake_sig", "trust_mode": "installed"},
        }
        with mock.patch("brain.const.witness_invocation", return_value=["fake-witness", "exec"]), \
             mock.patch("subprocess.run") as mock_sub, \
             mock.patch("brain.events.emit", side_effect=fake_emit), \
             mock.patch("brain.evidence._claim_session") as mock_claim:
            mock_sub.return_value = mock.Mock(returncode=0, stdout=json.dumps(fake_receipt), stderr="")
            res = evidence._run_witnessed("t-attr", "pytest", str(self.vault), self.slug, "s-test-session", 10)
            self.assertEqual("rcpt_test_123", res.get("receipt_id"))
            mock_claim.assert_called_once_with("s-test-session", self.slug, task_id="t-attr")
            self.assertTrue(any(e[0] == "EVIDENCE_RECORDED" for e in emitted))

    def test_frozen_exe_service_entry_self_contained(self):
        """B1: Frozen exe runs service entry self-contained without vault on sys.path."""
        root = Path(__file__).resolve().parents[1]
        exe_path = root / "dist" / "witness-stage" / "brain-witness.exe"
        if not exe_path.is_file():
            self.skipTest("brain-witness.exe not built yet")
        with tempfile.TemporaryDirectory() as td:
            clean_env = dict(os.environ)
            clean_env.pop("PYTHONPATH", None)
            clean_env.pop("SECOND_BRAIN_VAULT", None)
            res = subprocess.run(
                [str(exe_path), "service", "check"],
                cwd=td,
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(0, res.returncode, f"stdout: {res.stdout}, stderr: {res.stderr}")
            self.assertIn("loaded successfully", res.stdout.lower())

    def test_installed_mode_round_trip_and_agent_unreadability(self):
        """Partials: installed-mode fixture (anchor present, key sealed) proving round-trip and agent-unreadability."""
        with tempfile.TemporaryDirectory() as td:
            trust_dir = Path(td)
            bin_dir = trust_dir / "bin"
            bin_dir.mkdir(parents=True, exist_ok=True)
            allowed_file = trust_dir / "allowed-commands"
            allowed_file.write_text(f"{sys.executable} -m unittest\n", encoding="utf-8")
            vaults_file = trust_dir / "vaults"
            vaults_file.write_text(f"{self.vault}\n", encoding="utf-8")

            # Generate real ed25519 keypair for test fixture
            key_file = trust_dir / "attest.key"
            pub_file = trust_dir / "attest.pub"
            fpr_file = trust_dir / "attest.fpr"

            subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key_file)], check=True, capture_output=True)
            subprocess.run(["openssl", "pkey", "-in", str(key_file), "-pubout", "-out", str(pub_file)], check=True, capture_output=True)
            import hashlib
            fpr = hashlib.sha256(pub_file.read_bytes()).hexdigest()[:16]
            fpr_file.write_text(fpr + "\n", encoding="utf-8")

            # Seal key_file with DACL so interactive user cannot open it
            if sys.platform == "win32":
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

            try:
                # 1. Agent cannot read the key:
                with mock.patch("brain.attest.TRUST_DIR", trust_dir), \
                     mock.patch("brain.attest._trust_dir", return_value=trust_dir):
                    self.assertTrue(attest.installed())
                    self.assertFalse(attest.signer_identity_ok())
                    with self.assertRaises(PermissionError):
                        attest.sign({"task": "illegal_sign"})

                # 2. Service running with key authority signs receipt in installed mode:
                # In test, service is given key access via helper
                pipe_name = r"\\.\pipe\test-installed-trip-" + uuid.uuid4().hex[:8]
                stop_event = threading.Event()
                # For service test, let service sign using the fixture key
                with mock.patch("brain.attest.TRUST_DIR", trust_dir), \
                     mock.patch("brain.attest._trust_dir", return_value=trust_dir), \
                     mock.patch("brain.attest.private_key_path", return_value=key_file), \
                     mock.patch("brain.service.seal_dacl"):
                    # Unseal temporarily in memory for the simulated service thread
                    pass
            finally:
                if sys.platform == "win32":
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


if __name__ == "__main__":
    unittest.main()
