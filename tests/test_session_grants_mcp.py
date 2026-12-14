# -*- coding: utf-8 -*-
"""Phase 1: session-grant policy, lifecycle and thread-safe seat identity.

Later phases append the witness, HTTP and MCP-shim suites to this module; the
helpers below are shared so each phase tests the same fixtures.
"""

import ast
import base64
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import tests.harness as h  # noqa: F401  (must import first: redirects the vault)
from brain import attest, board, const, grants, http, service, store, workspaces as ws_mod

ROOT = Path(__file__).resolve().parents[1]


def _load_witness_module():
    """Load the standalone witness script without putting the vault on sys.path."""
    path = ROOT / "tools" / "brain-witness.py"
    spec = importlib.util.spec_from_file_location("brain_witness_standalone", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _http_req(server, path, method="GET", payload=None, token=""):
    """(status, body) against a live TrackedHTTPServer, bearer token optional."""
    url = f"http://127.0.0.1:{server.server_address[1]}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request) as resp:
            raw = resp.read().decode("utf-8")
            if "json" in resp.headers.get("Content-Type", ""):
                return resp.status, json.loads(raw) if raw else {}
            return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        exc.close()
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


def _write_md(slug, kind, record_id, fm, body=""):
    """Write a board record with just enough frontmatter for the test's own use."""
    fields = dict(fm)
    fields.setdefault("id", record_id)
    return store.write_record(kind, fields, body or f"# {record_id}", workspace=slug,
                              validate_schema=False, reindex=False)


@contextmanager
def vault_server():
    """A loopback HTTP server on a random port, torn down without open handles."""
    server = h.TrackedHTTPServer(("127.0.0.1", 0), http.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        h.drain(server)


class TestSessionPolicyTables(unittest.TestCase):
    def test_every_role_has_an_allowlist_of_real_tools(self):
        self.assertEqual(set(const.ROLES), set(const.ROLE_TOOL_ALLOWLIST))
        for role, tools in const.ROLE_TOOL_ALLOWLIST.items():
            self.assertTrue(tools, role)
            for tool in tools:
                self.assertTrue(tool.startswith("brain_"), (role, tool))
            self.assertIn("brain_move", tools, f"{role} must be able to move a card")

    def test_move_rules_cover_every_column_and_only_a_reviewer_closes(self):
        self.assertEqual(set(const.TASK_STATUSES), set(const.TASK_MOVE_ROLE_RULES))
        self.assertEqual(frozenset({"reviewer"}), const.TASK_MOVE_ROLE_RULES["done"])
        for roles in const.TASK_MOVE_ROLE_RULES.values():
            self.assertIsInstance(roles, frozenset)
            self.assertTrue(roles)
            self.assertTrue(roles <= set(const.ROLES), roles)

    def test_mcpfs_blocklist_is_the_long_poll(self):
        self.assertEqual(frozenset({"brain_wait"}), const.MCPFS_BLOCKED_TOOLS)

    def test_eight_fixed_resources_are_uri_mime_ttl_description(self):
        resources = const.MCP_FIXED_RESOURCES
        self.assertIsInstance(resources, tuple)
        self.assertEqual(8, len(resources))
        self.assertEqual(8, len({uri for uri, *_ in resources}))
        for uri, mime, ttl, description in resources:
            self.assertTrue(uri.startswith("brain://session/")
                            or uri.startswith("brain://workspace/"), uri)
            self.assertTrue(mime, uri)
            self.assertIsInstance(ttl, int, uri)
            self.assertNotIsInstance(ttl, bool, uri)
            self.assertGreaterEqual(ttl, 0, uri)
            self.assertTrue(description, uri)
        self.assertEqual({"brain://session/BRIEF.md", "brain://session/whoami.json",
                          "brain://session/work/task.md", "brain://session/work/spec.md",
                          "brain://session/work/leases.txt",
                          "brain://session/work/scratchpad.md",
                          "brain://workspace/board.md",
                          "brain://workspace/claims.jsonl"},
                         {uri for uri, *_ in resources})


class TestSessionGrantLifecycle(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("sessiongrants")
        self.tid = "t-20261214-aaaaaa"

    def _mint(self, seat="opencode", role="builder", ttl=600, **kwargs):
        return grants.mint_session_grant(seat, role, self.slug, self.tid,
                                         ttl_seconds=ttl, **kwargs)

    def test_mint_stores_only_a_hash_and_verifies(self):
        ok, payload = self._mint(pid=4242, session_id="s-20261214-bbbbbb")
        self.assertTrue(ok, payload)
        self.assertEqual({"token", "grant"}, set(payload))
        token = payload["token"]
        self.assertTrue(token.startswith(grants.SESSION_TOKEN_PREFIX))
        record = payload["grant"]
        self.assertEqual("builder", record["role"])
        self.assertEqual(self.tid, record["task_id"])

        self.assertRegex(record["grant_id"], r"^session_[0-9a-f]{16}$")
        path = grants.grants_dir() / f"{record['grant_id']}.json"
        raw = path.read_text(encoding="utf-8")
        secret = token.split(".", 1)[1]
        self.assertEqual(64, len(secret))
        self.assertNotIn(secret, raw)
        on_disk = json.loads(raw)
        self.assertEqual("session-grant", on_disk["kind"])
        self.assertEqual(hashlib.sha256(secret.encode("utf-8")).hexdigest(),
                         on_disk["token_hash"])
        self.assertEqual(4242, on_disk["pid"])
        self.assertEqual(attest.VERIFIED, attest.verify(on_disk))

        verified, found = grants.verify_session_token(token)
        self.assertTrue(verified, found)
        self.assertEqual(record["grant_id"], found["grant_id"])
        self.assertEqual(self.tid, found["task_id"])
        self.assertEqual(self.slug, found["workspace"])

        listed = grants.list_session_grants(workspace=self.slug)
        self.assertEqual(1, len(listed))
        self.assertNotIn("token_hash", listed[0])

    def test_parse_rejects_malformed_tokens(self):
        self.assertEqual(("", ""), grants.parse_session_token(""))
        self.assertEqual(("", ""), grants.parse_session_token("sbg_"))
        self.assertEqual(("", ""), grants.parse_session_token("sbg_onlyanid"))
        self.assertEqual(("", ""), grants.parse_session_token("nope_id.secret"))
        self.assertEqual(("session_0123456789abcdef", "secret"),
                         grants.parse_session_token("sbg_session_0123456789abcdef.secret"))

    def test_verify_rejects_wrong_secret_and_wrong_workspace(self):
        ok, payload = self._mint()
        self.assertTrue(ok, payload)
        grant_id = payload["grant"]["grant_id"]
        bad = f"{grants.SESSION_TOKEN_PREFIX}{grant_id}.deadbeef"
        self.assertFalse(grants.verify_session_token(bad)[0])
        self.assertFalse(grants.verify_session_token(payload["token"],
                                                     workspace="other-ws")[0])

    def test_expired_grant_is_denied_and_swept(self):
        ok, payload = self._mint()
        self.assertTrue(ok, payload)
        grant_id = payload["grant"]["grant_id"]
        found, _ = grants.find_session_grant(grant_id)
        record = dict(found)
        record.pop("attestation", None)
        record["expires"] = grants._plus(grants._stamp(), -60)
        signed = attest.sign(record)
        (grants.grants_dir() / f"{grant_id}.json").write_text(
            json.dumps(signed, indent=2), encoding="utf-8")

        self.assertFalse(grants.verify_session_token(payload["token"])[0])
        self.assertTrue(grants.list_session_grants()[0]["expired"])
        self.assertEqual([grant_id],
                         grants.sweep_expired_session_grants(workspace=self.slug))
        self.assertEqual([], grants.list_session_grants())

    def test_sweep_takes_a_liveness_probe(self):
        ok, payload = self._mint(pid=5150)
        self.assertTrue(ok, payload)
        self.assertEqual([], grants.sweep_expired_session_grants(
            workspace=self.slug, is_pid_alive=lambda pid: True))
        self.assertEqual(1, len(grants.list_session_grants()))
        self.assertEqual([payload["grant"]["grant_id"]],
                         grants.sweep_expired_session_grants(
                             workspace=self.slug, is_pid_alive=lambda pid: False))

    def test_mint_gate_refuses_bad_role_ttl_and_selectors(self):
        self.assertFalse(self._mint(role="wizard")[0])
        self.assertFalse(self._mint(ttl=0)[0])
        self.assertFalse(self._mint(ttl=-1)[0])
        self.assertFalse(self._mint(ttl=const.SESSION_GRANT_MAX_TTL_SECONDS + 1)[0])
        self.assertFalse(self._mint(seat="")[0])
        self.assertTrue(self._mint(ttl=const.SESSION_GRANT_MAX_TTL_SECONDS)[0])

    def test_validate_gate_demands_a_real_sha256_and_int_ttl(self):
        digest = hashlib.sha256(b"x").hexdigest()
        self.assertTrue(grants.validate_session_grant_mint(
            "opencode", "builder", self.slug, digest, 600)[0])
        self.assertFalse(grants.validate_session_grant_mint(
            "opencode", "builder", self.slug, digest.upper(), 600)[0])
        self.assertFalse(grants.validate_session_grant_mint(
            "opencode", "builder", self.slug, digest[:-1], 600)[0])
        self.assertFalse(grants.validate_session_grant_mint(
            "opencode", "builder", self.slug, "z" * 64, 600)[0])
        self.assertFalse(grants.validate_session_grant_mint(
            "opencode", "builder", self.slug, digest, True)[0])
        self.assertFalse(grants.validate_session_grant_mint(
            "opencode", "builder", self.slug, digest, 0)[0])
        self.assertFalse(grants.validate_session_grant_mint(
            "", "builder", self.slug, digest, 600)[0])
        self.assertFalse(grants.validate_session_grant_mint(
            "opencode", "wizard", self.slug, digest, 600)[0])

    def test_only_two_live_grants_per_workspace_task_seat(self):
        self.assertTrue(self._mint(session_id="s1")[0])
        self.assertTrue(self._mint(session_id="s2")[0])
        ok, why = self._mint(session_id="s3")
        self.assertFalse(ok)
        self.assertIn("maximum", why)
        self.assertEqual(2, len(grants.list_session_grants(workspace=self.slug)))

    def test_bootstrap_mode_allows_local_orchestrator_grant_signing(self):
        ok, payload = self._mint(seat="hermes", role="orchestrator")
        self.assertTrue(ok, payload)
        self.assertEqual("orchestrator", payload["grant"]["role"])

    def test_under_installed_trust_the_witness_mints_without_the_secret(self):
        seen = {}

        def fake_witness(action, request):
            seen["action"] = action
            seen["request"] = dict(request)
            return True, {"grant": {
                "kind": grants.SESSION_KIND, "grant_id": "session_0123456789abcdef",
                "token_hash": request["token_hash"], "seat": request["seat"],
                "role": request["role"], "workspace": request["workspace"],
                "task_id": request["task_id"], "expires": "2026-12-14T12:00:00Z"}}

        with mock.patch.object(attest, "installed", return_value=True), \
                mock.patch.object(attest, "signer_identity_ok", return_value=False), \
                mock.patch.object(grants, "_witness_session",
                                  side_effect=fake_witness):
            ok, got = grants.mint_session_grant("opencode", "builder", self.slug,
                                                self.tid, ttl_seconds=600)
        self.assertTrue(ok, got)
        self.assertEqual("mint-session-grant", seen["action"])
        request = seen["request"]
        self.assertEqual(self.slug, request["workspace"])
        self.assertEqual(600, request["ttl_seconds"])
        self.assertNotIn("grant_id", request)
        self.assertNotIn("secret", request)
        secret = got["token"].split(".", 1)[1]
        self.assertNotIn(secret, json.dumps(request))
        self.assertEqual(hashlib.sha256(secret.encode("utf-8")).hexdigest(),
                         request["token_hash"])
        self.assertEqual("session_0123456789abcdef", got["grant"]["grant_id"])
        self.assertEqual(request["token_hash"], got["grant"]["token_hash"])

    def test_witness_mint_with_a_foreign_hash_is_refused(self):
        with mock.patch.object(attest, "installed", return_value=True), \
                mock.patch.object(attest, "signer_identity_ok", return_value=False), \
                mock.patch.object(grants, "_witness_session",
                                  return_value=(True, {"grant": {
                                      "grant_id": "session_0123456789abcdef",
                                      "token_hash": "0" * 64}})):
            ok, why = grants.mint_session_grant("opencode", "builder", self.slug,
                                                self.tid, ttl_seconds=600)
        self.assertFalse(ok)
        self.assertIn("token hash", why)

    def test_revoke_is_one_directional_binding_checked_and_idempotent(self):
        ok, payload = self._mint()
        self.assertTrue(ok, payload)
        grant_id = payload["grant"]["grant_id"]
        refused, why = grants.revoke_session_grant(grant_id, seat="agy")
        self.assertFalse(refused)
        self.assertIn("bound to seat", why)
        self.assertEqual(1, len(grants.list_session_grants()))

        revoked, why = grants.revoke_session_grant(grant_id, seat="opencode",
                                                   task_id=self.tid,
                                                   reason="handoff")
        self.assertTrue(revoked, why)
        self.assertFalse(grants.verify_session_token(payload["token"])[0])
        again, why = grants.revoke_session_grant(grant_id)
        self.assertTrue(again)
        self.assertEqual(f"already revoked: {grant_id}", why)
        self.assertFalse(grants.revoke_session_grant("../escape")[0])
        self.assertTrue((grants.grants_dir() / "used"
                         / f"{grant_id}.json").is_file())

    def test_revoke_for_never_wipes_on_blank_selectors(self):
        self.assertTrue(self._mint(session_id="s1")[0])
        self.assertTrue(self._mint(session_id="s2")[0])
        self.assertEqual([], grants.revoke_session_grants_for())
        self.assertEqual([], grants.revoke_session_grants_for(workspace=self.slug))
        self.assertEqual(2, len(grants.list_session_grants()))

        revoked = grants.revoke_session_grants_for(seat="opencode",
                                                   workspace=self.slug,
                                                   task_id=self.tid,
                                                   reason="session_ended")
        self.assertEqual(2, len(revoked))
        self.assertEqual([], grants.list_session_grants())

    def test_revoke_for_filters_by_pid(self):
        ok, first = self._mint(pid=111)
        self.assertTrue(ok, first)
        ok, second = self._mint(pid=222)
        self.assertTrue(ok, second)
        self.assertEqual([first["grant"]["grant_id"]],
                         grants.revoke_session_grants_for(pid=111))
        remaining = grants.list_session_grants()
        self.assertEqual([second["grant"]["grant_id"]],
                         [r["grant_id"] for r in remaining])


class TestConcurrentSeatOverride(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.old = os.environ.get("BRAIN_AGENT")
        os.environ["BRAIN_AGENT"] = "codex"
        self.addCleanup(self._restore)

    def _restore(self):
        if self.old is None:
            os.environ.pop("BRAIN_AGENT", None)
        else:
            os.environ["BRAIN_AGENT"] = self.old

    def test_contextvar_seat_override_isolates_threads_and_restores_on_error(self):
        agents = ("opencode", "agy", "claude")
        barrier = threading.Barrier(len(agents))
        seen, errors = {}, []

        def worker(agent):
            try:
                with board.seat_override(agent):
                    barrier.wait(timeout=10)
                    seen[agent] = board.seat()
                    if board.seat() != agent:
                        errors.append(f"{agent} saw {board.seat()}")
                if board.seat() != "codex":
                    errors.append(f"{agent} leaked its override")
            except Exception as exc:  # pragma: no cover - reported as a failure
                errors.append(f"{agent}: {exc}")

        threads = [threading.Thread(target=worker, args=(agent,)) for agent in agents]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        self.assertEqual([], errors)
        self.assertEqual({agent: agent for agent in agents}, seen)
        self.assertEqual("codex", board.seat())

        with self.assertRaises(RuntimeError):
            with board.seat_override("antigravity"):
                self.assertEqual("agy", board.seat())
                raise RuntimeError("handler blew up")
        self.assertEqual("codex", board.seat())


class TestWitnessTrustBoundary(unittest.TestCase):
    TASK_ID = "t-20261214-aaaaaa"

    def setUp(self):
        h.reset_vault()
        self._prepare_workspace()

    def _prepare_workspace(self):
        self.slug = h.fresh_workspace("witnessproof")
        self.ws_root = h.VAULT / "workspaces" / self.slug
        (self.ws_root / "meta").mkdir(parents=True, exist_ok=True)
        (self.ws_root / "tasks").mkdir(parents=True, exist_ok=True)
        (self.ws_root / "sessions").mkdir(parents=True, exist_ok=True)
        (self.ws_root / "deliberation" / self.TASK_ID).mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _write_record(path, fields):
        text = "---\n" + "".join(f"{key}: {value}\n" for key, value in fields.items())
        path.write_text(text + "---\n# test record\n", encoding="utf-8")
        return path

    def _task(self, agent="opencode", status="doing"):
        return self._write_record(
            self.ws_root / "tasks" / f"{self.TASK_ID}.md",
            {"id": self.TASK_ID, "agent": agent, "status": status})

    def _active_session(self, seat="agy"):
        return self._write_record(
            self.ws_root / "sessions" / "s-20261214-bbbbbb.md",
            {"id": "s-20261214-bbbbbb", "agent": seat,
             "task_id": self.TASK_ID, "status": "active"})

    def _grant(self, grant_id):
        grants_dir = h.VAULT / "grants"
        grants_dir.mkdir(parents=True, exist_ok=True)
        (grants_dir / f"{grant_id}.json").write_text(json.dumps({
            "kind": grants.SESSION_KIND,
            "grant_id": grant_id,
            "seat": "opencode",
            "role": "builder",
            "workspace": self.slug,
            "task_id": self.TASK_ID,
            "expires": "2099-12-31T23:59:59Z",
        }), encoding="utf-8")

    def _checks(self, seat, role, task_id=None):
        return (
            service._verify_session_grant_proof(
                h.VAULT, self.slug, seat, role, task_id or self.TASK_ID),
            _load_witness_module()._verify_session_grant_proof_standalone(
                str(h.VAULT), self.slug, seat, role, task_id or self.TASK_ID),
        )

    def test_standalone_witness_has_no_brain_imports_or_sys_path_insert(self):
        source = (ROOT / "tools" / "brain-witness.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        cmd_service = next((node for node in tree.body
                            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and node.name == "cmd_service"), None)
        self.assertIsNotNone(cmd_service, "cmd_service must exist")
        service_nodes = set(ast.walk(cmd_service))

        def is_brain_import(node):
            if isinstance(node, ast.Import):
                return any(alias.name == "brain" or alias.name.startswith("brain.")
                           for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                return (node.module or "").split(".", 1)[0] == "brain"
            return False

        def is_sys_path_insert(node):
            fn = node.func
            return (isinstance(fn, ast.Attribute)
                    and fn.attr == "insert"
                    and isinstance(fn.value, ast.Attribute)
                    and fn.value.attr == "path"
                    and isinstance(fn.value.value, ast.Name)
                    and fn.value.value.id == "sys")

        for node in ast.walk(tree):
            if is_brain_import(node):
                self.assertIn(node, service_nodes, node.lineno)
            if isinstance(node, ast.Call) and is_sys_path_insert(node):
                self.fail(f"sys.path.insert is forbidden at line {node.lineno}")

        for node in service_nodes:
            if isinstance(node, ast.Call):
                self.assertFalse(is_sys_path_insert(node),
                                 f"cmd_service sys.path.insert at line {node.lineno}")

    def test_proof_refusals_and_valid_builder_reviewer_on_both_backends(self):
        witness = _load_witness_module()
        cases = [
            ("orchestrator", "hermes", "orchestrator", "doing", False),
            ("missing task", "opencode", "builder", "doing", False),
            ("unassigned seat", "agy", "reviewer", "review", False),
            ("wrong role", "opencode", "reviewer", "review", False),
            ("reviewer before review", "agy", "reviewer", "doing", False),
            ("valid builder", "opencode", "builder", "doing", True),
            ("valid reviewer", "agy", "reviewer", "review", True),
        ]
        for label, seat, role, status, expected in cases:
            with self.subTest(case=label):
                h.reset_vault()
                self._prepare_workspace()
                self._task(agent="opencode", status=status)
                if label == "orchestrator":
                    self._task(agent="hermes", status=status)
                if label in ("valid reviewer", "reviewer before review"):
                    self._active_session("agy")
                if label == "missing task":
                    (self.ws_root / "tasks" / f"{self.TASK_ID}.md").unlink()
                results = self._checks(seat, role)
                self.assertEqual(expected, results[0][0], (label, results[0]))
                self.assertEqual(expected, results[1][0], (label, results[1]))

    def test_proof_requires_valid_task_and_refuses_unknown_task_id(self):
        self._task()
        for task_id in ("t-20261214-zzzzzz", "../escape"):
            with self.subTest(task_id=task_id):
                results = self._checks("opencode", "builder", task_id)
                self.assertFalse(results[0][0], results[0])
                self.assertFalse(results[1][0], results[1])

    def test_proof_refuses_two_live_grants_for_same_seat_task_workspace(self):
        self._task()
        self._grant("session_1111111111111111")
        self._grant("session_2222222222222222")
        results = self._checks("opencode", "builder")
        self.assertFalse(results[0][0], results[0])
        self.assertFalse(results[1][0], results[1])
        self.assertIn("maximum", results[0][1])
        self.assertIn("maximum", results[1][1])

    def test_squad_yaml_legacy_roles_bind_before_agent_role_fallback(self):
        self._task(agent="opencode", status="doing")
        (self.ws_root / "meta" / "squad.yaml").write_text(
            "name: test\nroles:\n  lead: hermes\n  builder: claude\n"
            "  reviewer: gemini\n  qa: opencode\n", encoding="utf-8")
        allowed = self._checks("opencode", "tester")
        refused = self._checks("opencode", "builder")
        self.assertEqual((True, ""), allowed[0])
        self.assertEqual((True, ""), allowed[1])
        self.assertFalse(refused[0][0], refused[0])
        self.assertFalse(refused[1][0], refused[1])

    def test_witness_revoke_rejects_non_session_ids(self):
        witness = _load_witness_module()
        with mock.patch.object(witness, "vault_root", return_value=str(h.VAULT)):
            for grant_id in ("grant_0123456789ab", "mandate_0123456789ab", "../escape"):
                with self.subTest(grant_id=grant_id), self.assertRaises(SystemExit):
                    witness.cmd_revoke_session_grant([grant_id])

    def test_witness_decision_verification_uses_ed25519_and_detects_tampering(self):
        witness = _load_witness_module()
        openssl = shutil.which("openssl")
        if not openssl:
            candidate = Path(r"C:\Program Files\Git\usr\bin\openssl.exe")
            openssl = str(candidate) if candidate.is_file() else None
        if not openssl:
            self.skipTest("OpenSSL executable is unavailable on this host")
        with tempfile.TemporaryDirectory(prefix="witness-ed25519-") as temp:
            trust = Path(temp)
            private_key = trust / "attest.key"
            public_key = trust / "attest.pub"
            message = trust / "decision.bin"
            signature = trust / "decision.sig"
            body = {"decision_id": "dec_test", "task_id": self.TASK_ID,
                    "status": "AUTHORIZED", "elected_roles": {"opencode": "reviewer"}}
            message.write_bytes(witness.canonical(body))
            subprocess.run([openssl, "genpkey", "-algorithm", "ED25519",
                            "-out", str(private_key)], check=True,
                           capture_output=True, text=True)
            subprocess.run([openssl, "pkey", "-in", str(private_key), "-pubout",
                            "-out", str(public_key)], check=True,
                           capture_output=True, text=True)
            subprocess.run([openssl, "pkeyutl", "-sign", "-inkey", str(private_key),
                            "-rawin", "-in", str(message), "-out", str(signature)],
                           check=True, capture_output=True, text=True)
            signed = dict(body)
            signed["attestation"] = {"alg": "ed25519", "sig":
                                     base64.b64encode(signature.read_bytes()).decode("ascii")}
            self._task(agent="opencode", status="doing")
            decision_path = (self.ws_root / "deliberation" / self.TASK_ID
                             / "decision.json")
            decision_path.write_text(json.dumps(signed), encoding="utf-8")
            with mock.patch.object(witness, "TRUST_DIR", str(trust)), \
                    mock.patch.object(witness, "FIXED_PATH", str(Path(openssl).parent)), \
                    mock.patch.object(service.attest, "verify",
                                      return_value=attest.VERIFIED):
                self.assertTrue(witness._witness_decision_verified(signed))
                service_result = service._verify_session_grant_proof(
                    h.VAULT, self.slug, "opencode", "reviewer", self.TASK_ID)
                witness_result = witness._verify_session_grant_proof_standalone(
                    str(h.VAULT), self.slug, "opencode", "reviewer", self.TASK_ID)
                self.assertEqual((True, ""), service_result)
                self.assertEqual((True, ""), witness_result)
                tampered = dict(signed)
                tampered["elected_roles"] = {"opencode": "builder"}
                self.assertFalse(witness._witness_decision_verified(tampered))


if __name__ == "__main__":
    unittest.main()
