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
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import tests.harness as h  # noqa: F401  (must import first: redirects the vault)
from brain import (attest, board, const, coordination, daemon, dispatch, grants, http,
                   maintenance, service, store, workspaces as ws_mod)

ROOT = Path(__file__).resolve().parents[1]


def _load_witness_module():
    """Load the standalone witness script without putting the vault on sys.path."""
    path = ROOT / "tools" / "brain-witness.py"
    spec = importlib.util.spec_from_file_location("brain_witness_standalone", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_http_shim():
    """Load the HTTP shim by path so the suite does not depend on mcp being a package."""
    path = ROOT / "mcp" / "brain_mcp_http.py"
    spec = importlib.util.spec_from_file_location("brain_mcp_http_phase3", path)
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
            content_type = resp.headers.get("Content-Type", "").split(";", 1)[0].lower()
            if content_type == "application/json" or content_type.endswith("+json"):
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

    def test_nine_fixed_resources_are_uri_mime_ttl_description(self):
        resources = const.MCP_FIXED_RESOURCES
        self.assertIsInstance(resources, tuple)
        self.assertEqual(9, len(resources))
        self.assertEqual(9, len({uri for uri, *_ in resources}))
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
                          "brain://workspace/claims.jsonl",
                          "brain://session/ecc.md"},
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

    def test_concurrent_http_posts_use_per_token_seat_not_server_env(self):
        h.reset_vault()
        slug = h.fresh_workspace("seat-http")
        os.environ["BRAIN_AGENT"] = "codex"
        tokens = {}
        for seat, role in (("opencode", "builder"), ("agy", "reviewer")):
            ok, minted = grants.mint_session_grant(seat, role, slug,
                                                   "t-20261214-seat01")
            self.assertTrue(ok, minted)
            tokens[seat] = minted["token"]
        with vault_server() as server:
            barrier = threading.Barrier(2)
            results = {}

            def post(seat):
                barrier.wait(timeout=10)
                results[seat] = _http_req(
                    server, "/api/notes", method="POST",
                    payload={"text": f"note from {seat}", "workspace": slug},
                    token=tokens[seat])

            threads = [threading.Thread(target=post, args=(seat,))
                       for seat in tokens]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)
            self.assertEqual({"opencode", "agy"}, set(results))
            self.assertEqual({200}, {status for status, _ in results.values()})
            stored = coordination.read_notes(workspace=slug, limit=20)
            self.assertEqual({"opencode", "agy"}, {note["agent"] for note in stored})
            self.assertEqual("codex", os.environ["BRAIN_AGENT"])
        self.assertEqual("codex", os.environ["BRAIN_AGENT"])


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


class TestHttpSessionGatesAndResources(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.alpha = h.fresh_workspace("ws-alpha")
        alpha_path = ws_mod.entry(self.alpha).get("path", "")
        ws_mod.register(self.alpha, path=alpha_path, make_default=True)
        self.beta = h.fresh_workspace("ws-beta")
        self.operator_token = http.ensure_token()
        self.server_cm = vault_server()
        self.server = self.server_cm.__enter__()
        self.addCleanup(self.server_cm.__exit__, None, None, None)

    def _grant(self, seat="opencode", role="builder", workspace=None,
               task_id="t-20261214-gate01", session_id=""):
        ok, value = grants.mint_session_grant(
            seat, role, workspace or self.alpha, task_id,
            session_id=session_id)
        self.assertTrue(ok, value)
        return value["token"], value["grant"]["grant_id"]

    def _record(self, kind, record_id, fields, body="# test record"):
        values = dict(fields)
        values.setdefault("id", record_id)
        return store.write_record(kind, values, body, workspace=fields["workspace"],
                                  validate_schema=False, reindex=False)

    def _task(self, record_id="t-20261214-gate01", status="backlog",
              workspace=None, agent="opencode", spec_id=""):
        slug = workspace or self.alpha
        return self._record("tasks", record_id, {
            "id": record_id, "workspace": slug, "agent": agent,
            "status": status, "title": f"Task {record_id}", "spec_id": spec_id,
            "created": "2026-12-14T10:00:00Z", "updated": "2026-12-14T10:00:00Z",
        })

    def _session(self, session_id="s-20261214-gate01", seat="opencode",
                 workspace=None, task_id="t-20261214-gate01", worktree="tree-a",
                 files=None):
        slug = workspace or self.alpha
        return self._record("sessions", session_id, {
            "id": session_id, "workspace": slug, "agent": seat,
            "task_id": task_id, "task": "Phase 3", "status": "active",
            "worktree": worktree, "files": files or ["brain/http.py"],
            "lease_expires": "2099-12-31T23:59:59Z", "started": "2026-12-14T10:00:00Z",
        }, "## Progress\n- working\n\n## Outcomes\n(pending)")

    def _req(self, path, method="GET", payload=None, token=""):
        return _http_req(self.server, path, method=method, payload=payload, token=token)

    def test_loopback_get_parity_and_policy_resource_authentication(self):
        self.assertEqual(200, self._req("/api/health")[0])
        self.assertEqual(200, self._req("/api/tasks?workspace=" + self.alpha)[0])
        self.assertEqual(401, self._req("/api/session/policy")[0])
        self.assertEqual(401, self._req("/api/resources/session%2Fwhoami.json")[0])
        self.assertEqual(401, self._req("/api/session/policy", token="sbg_invalid.bad")[0])
        status, policy = self._req("/api/session/policy", token=self.operator_token)
        self.assertEqual(200, status)
        self.assertEqual("operator", policy["kind"])
        self.assertIsNone(policy["allowed_tools"])

    def test_session_role_workspace_and_seat_gates(self):
        token, _ = self._grant()
        self._task()
        self.assertEqual(403, self._req("/api/dispatch", "POST", {
            "task_id": "t-20261214-gate01", "workspace": self.alpha}, token)[0])
        self.assertEqual(403, self._req("/api/tasks?workspace=" + self.beta,
                                        token=token)[0])
        self.assertEqual(403, self._req("/api/tasks?all=1", token=token)[0])
        self.assertEqual(200, self._req("/api/tasks", token=token)[0])
        self.assertEqual(403, self._req("/api/notes", "POST", {
            "text": "spoof", "agent": "agy", "workspace": self.alpha}, token)[0])

    def test_reviewer_dispute_validates_workspace_and_bound_by(self):
        from brain import knowledge
        token, _ = self._grant("agy", "reviewer")
        claim = knowledge.add("phase3 dispute test", workspace=self.alpha,
                              source="tests/test_session_grants_mcp.py")
        claim_id = claim.get("id") or claim.get("claim_id")
        status, response = self._req(f"/api/claims/{claim_id}/dispute", "POST", {
            "reason": "reviewed", "by": "codex", "workspace": self.alpha}, token)
        self.assertEqual(403, status)
        status, response = self._req(f"/api/claims/{claim_id}/dispute", "POST", {
            "reason": "reviewed", "by": "agy", "workspace": self.beta}, token)
        self.assertEqual(403, status)
        status, response = self._req(f"/api/claims/{claim_id}/dispute", "POST", {
            "reason": "reviewed", "by": "agy", "workspace": self.alpha}, token)
        self.assertEqual(200, status, response)

    def test_task_column_force_and_session_ownership_gates(self):
        planner, _ = self._grant("codex", "planner")
        builder, _ = self._grant("opencode", "builder")
        reviewer, _ = self._grant("agy", "reviewer")
        for task_id in ("t-20261214-plan01", "t-20261214-build1",
                        "t-20261214-review1"):
            self._task(task_id)
        self.assertEqual(403, self._req("/api/tasks/t-20261214-plan01/move", "POST", {
            "status": "done", "workspace": self.alpha}, planner)[0])
        self.assertEqual(403, self._req("/api/tasks/t-20261214-build1/move", "POST", {
            "status": "planning", "workspace": self.alpha}, builder)[0])
        self.assertEqual(403, self._req("/api/tasks/t-20261214-review1/move", "POST", {
            "status": "ready", "workspace": self.alpha}, reviewer)[0])
        self.assertEqual(403, self._req("/api/tasks/t-20261214-review1/move", "POST", {
            "status": "done", "force": True, "workspace": self.alpha}, reviewer)[0])
        status, moved = self._req("/api/tasks/t-20261214-build1/move", "POST", {
            "status": "running", "workspace": self.alpha}, builder)
        self.assertEqual(200, status, moved)
        self.assertEqual(403, self._req("/api/tasks/t-20261214-review1/move", "POST", {
            "status": "running", "agent": "agy", "workspace": self.alpha}, builder)[0])
        self._session("s-20261214-owned01", seat="agy")
        self.assertEqual(403, self._req("/api/sessions/s-20261214-owned01/update", "POST", {
            "progress": "spoof", "workspace": self.alpha}, builder)[0])

    def test_session_end_revokes_its_token_and_operator_end_scopes_revocation(self):
        old_agent = os.environ.get("BRAIN_AGENT")
        self.addCleanup(lambda: os.environ.pop("BRAIN_AGENT", None)
                        if old_agent is None else os.environ.__setitem__("BRAIN_AGENT", old_agent))
        self._session("s-20261214-end0001", seat="opencode")
        token, grant_id = self._grant("opencode", "builder", session_id="s-20261214-end0001")
        status, _ = self._req("/api/sessions/s-20261214-end0001/end", "POST", {
            "summary": "done", "workspace": self.alpha}, token)
        self.assertEqual(200, status)
        self.assertEqual(401, self._req("/api/session/policy", token=token)[0])

        self._session("s-20261214-end0002", seat="opencode", task_id="t-20261214-op02")
        self._task("t-20261214-op02")
        op_token, op_grant = self._grant("opencode", "builder", task_id="t-20261214-op02",
                                         session_id="s-20261214-end0002")
        other_token, other_grant = self._grant("agy", "reviewer", task_id="t-20261214-oth02")
        os.environ["BRAIN_AGENT"] = "opencode"
        status, ended = self._req("/api/sessions/s-20261214-end0002/end", "POST", {
            "summary": "operator closure", "workspace": self.alpha}, self.operator_token)
        self.assertEqual(200, status, ended)
        self.assertEqual("opencode", ended["agent"])
        self.assertEqual("t-20261214-op02", ended["task_id"])
        self.assertEqual(401, self._req("/api/session/policy", token=op_token)[0])
        self.assertEqual(200, self._req("/api/session/policy", token=other_token)[0])
        os.environ.pop("BRAIN_AGENT", None)

    def test_session_delete_patch_denied_but_operator_allowed(self):
        orchestrator, _ = self._grant("hermes", "orchestrator")
        self._task("t-20261214-delete1")
        self.assertEqual(403, self._req("/api/tasks/t-20261214-delete1?workspace=" + self.alpha,
                                        "DELETE", token=orchestrator)[0])
        self.assertEqual(403, self._req("/api/tasks/t-20261214-delete1", "PATCH",
                                        token=orchestrator)[0])
        status, _ = self._req("/api/tasks/t-20261214-delete1?workspace=" + self.alpha,
                              "DELETE", token=self.operator_token)
        self.assertEqual(200, status)
        status, _ = self._req("/api/tasks/t-20261214-delete1", "PATCH",
                              token=self.operator_token)
        self.assertEqual(405, status)

    def test_fixed_resources_and_worktree_propagation(self):
        from brain import knowledge
        self._task(spec_id="spec-phase3")
        knowledge.add("fixed resource claim", workspace=self.alpha,
                      source="tests/test_session_grants_mcp.py")
        self._session(worktree="tree-alpha", files=["brain/http.py", "brain/coordination.py"])
        token, _ = self._grant("opencode", "builder", session_id="s-20261214-gate01")
        for uri, *_ in const.MCP_FIXED_RESOURCES:
            rel = uri.removeprefix("brain://")
            status, body = self._req("/api/resources/" + __import__("urllib.parse").parse.quote(rel, safe="/"),
                                     token=token)
            self.assertEqual(200, status, (uri, body))
        status, whoami = self._req("/api/resources/session/whoami.json", token=token)
        self.assertEqual(200, status)
        self.assertEqual("tree-alpha", whoami["worktree"])
        self.assertEqual(["brain/http.py", "brain/coordination.py"], whoami["leased_files"])
        sessions = self._req("/api/sessions?workspace=" + self.alpha, token=token)[1]
        self.assertEqual("tree-alpha", sessions[0]["worktree"])
        seen = {}
        with mock.patch.object(coordination, "check_files",
                               side_effect=lambda files, **kwargs:
                               (seen.update(kwargs) or [])):
            check = self._req("/api/check-files?workspace=" + self.alpha
                              + "&files=brain%2Fhttp.py&worktree=tree-beta", token=token)[1]
        self.assertTrue(check["ok"])
        self.assertEqual("tree-beta", seen["worktree"])
        claims = self._req("/api/resources/workspace/claims.jsonl", token=token)[1]
        self.assertTrue(claims.strip())
        for line in claims.splitlines():
            json.loads(line)
        self.assertEqual(404, self._req("/api/resources/unknown", token=token)[0])
        _, policy = self._req("/api/session/policy?client=mcpfs", token=token)
        self.assertNotIn("brain_wait", policy["allowed_tools"])


class TestMcpHttpShimMultiTokenIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shim = _load_http_shim()

    def setUp(self):
        h.reset_vault()
        self.alpha = h.fresh_workspace("shim-alpha")
        self.beta = h.fresh_workspace("shim-beta")
        self.operator_token = http.ensure_token()
        self.server_cm = vault_server()
        self.server = self.server_cm.__enter__()
        self.addCleanup(self.server_cm.__exit__, None, None, None)
        self.old_base = self.shim.BASE
        self.shim.BASE = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.addCleanup(setattr, self.shim, "BASE", self.old_base)
        self.tokens = {}
        for seat, role in (("opencode", "builder"), ("agy", "reviewer")):
            ok, value = grants.mint_session_grant(seat, role, self.alpha,
                                                   "t-20261214-shim01")
            self.assertTrue(ok, value)
            self.tokens[role] = value["token"]

    def test_token_switches_do_not_bleed_policy_and_resources_work(self):
        env_name = "BRAIN_SESSION_TOKEN"
        old = os.environ.pop(env_name, None)
        self.addCleanup(lambda: os.environ.pop(env_name, None)
                        if old is None else os.environ.__setitem__(env_name, old))

        os.environ[env_name] = self.tokens["builder"]
        builder_tools = self.shim.handle({"jsonrpc": "2.0", "id": 1,
                                          "method": "tools/list"})["result"]["tools"]
        builder_names = {tool["name"] for tool in builder_tools}
        self.assertIn("brain_claim", builder_names)
        self.assertNotIn("brain_review", builder_names)
        with self.assertRaisesRegex(self.shim.GapError, "ROLE GATE"):
            self.shim.call_tool("brain_review", {"claim_id": "c"})
        with self.assertRaises(self.shim.GapError):
            self.shim.call_tool("brain_brief", {"workspace": self.beta})

        os.environ[env_name] = self.tokens["reviewer"]
        reviewer_tools = self.shim.handle({"jsonrpc": "2.0", "id": 2,
                                           "method": "tools/list"})["result"]["tools"]
        reviewer_names = {tool["name"] for tool in reviewer_tools}
        self.assertIn("brain_review", reviewer_names)
        self.assertNotIn("brain_claim", reviewer_names)
        with self.assertRaises(self.shim.GapError):
            self.shim.call_tool("brain_dispute", {"claim_id": "c", "by": "codex"})

        resources = self.shim.handle({"jsonrpc": "2.0", "id": 3,
                                      "method": "resources/list"})["result"]["resources"]
        self.assertEqual(9, len(resources))
        self.assertTrue(all("ttlMs" in item["_meta"] for item in resources))
        uri = "brain://session/whoami.json"
        read = self.shim.handle({"jsonrpc": "2.0", "id": 4,
                                 "method": "resources/read",
                                 "params": {"uri": uri}})
        self.assertEqual(uri, read["result"]["contents"][0]["uri"])
        missing = self.shim.handle({"jsonrpc": "2.0", "id": 5,
                                    "method": "resources/read",
                                    "params": {"uri": "brain://unknown"}})
        self.assertEqual(-32002, missing["error"]["code"])

        os.environ.pop(env_name)
        operator_tools = self.shim.handle({"jsonrpc": "2.0", "id": 6,
                                           "method": "tools/list"})["result"]["tools"]
        self.assertEqual({name for name, *_ in self.shim.TOOL_DEFS},
                         {tool["name"] for tool in operator_tools})


class TestAsyncDispatchAndReaping(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("async-grants")
        self.card = board.create_task(title="Run dispatched worker", workspace=self.slug,
                                      agent="opencode")

    def _child_argv(self, code):
        return [sys.executable, "-c", code]

    def _assert_retired(self, grant_id):
        self.assertFalse(grants.find_session_grant(grant_id)[0])
        self.assertTrue((grants.grants_dir() / "used" / f"{grant_id}.json").is_file())

    def test_wait_dispatch_injects_token_and_revokes_synchronously(self):
        marker = h.VAULT / "wait-session-token.txt"
        code = ("import os,pathlib; pathlib.Path(%r).write_text("
                "os.environ.get(%r, ''), encoding='utf-8')") % (
                    str(marker), const.SESSION_TOKEN_ENV)
        with mock.patch.object(dispatch, "cli_argv", return_value=self._child_argv(code)):
            result = dispatch.dispatch(self.card["id"], workspace=self.slug,
                                       wait=True, timeout=10)

        self.assertTrue(result["ok"], result)
        token = marker.read_text(encoding="utf-8")
        self.assertTrue(token.startswith(grants.SESSION_TOKEN_PREFIX))
        grant_id, secret = grants.parse_session_token(token)
        self.assertTrue(secret)
        self.assertEqual(grant_id, result["session_grant_id"])
        self._assert_retired(grant_id)
        run_rec = dispatch.read_run_record(self.slug, self.card["id"])
        self.assertTrue(run_rec["grant_revoked"])

    def test_async_dispatch_reaps_grant_after_pid_exits(self):
        marker = h.VAULT / "async-session-token.txt"
        code = ("import os,pathlib,time; print('started', flush=True); "
                "pathlib.Path(%r).write_text(os.environ.get(%r, ''), encoding='utf-8'); "
                "time.sleep(30)") % (str(marker), const.SESSION_TOKEN_ENV)
        with mock.patch.object(dispatch, "cli_argv", return_value=self._child_argv(code)):
            result = dispatch.dispatch(self.card["id"], workspace=self.slug,
                                       wait=False, first_output_seconds=2)

        try:
            self.assertTrue(result["ok"], result)
            token = marker.read_text(encoding="utf-8")
            grant_id, secret = grants.parse_session_token(token)
            self.assertTrue(secret)
            self.assertEqual(grant_id, result["session_grant_id"])
            run_rec = dispatch.read_run_record(self.slug, self.card["id"])
            self.assertEqual(grant_id, run_rec["session_grant_id"])
            self.assertFalse(run_rec["grant_revoked"])
            with mock.patch.object(daemon, "pid_alive", return_value=True):
                self.assertEqual([], daemon.reap_dead_run_grants(self.slug))
            with mock.patch.object(daemon, "pid_alive", return_value=False):
                self.assertEqual([grant_id], daemon.reap_dead_run_grants(self.slug))
            self._assert_retired(grant_id)
            run_rec = dispatch.read_run_record(self.slug, self.card["id"])
            self.assertTrue(run_rec["grant_revoked"])
        finally:
            daemon._kill_pid(result.get("pid"))

    def test_dispatch_stall_and_launch_failure_revoke_grant(self):
        minted = []
        mint = grants.mint_session_grant

        def capture_mint(*args, **kwargs):
            ok, payload = mint(*args, **kwargs)
            if ok:
                minted.append(payload["grant"]["grant_id"])
            return ok, payload

        silent = self._child_argv("import time; time.sleep(30)")
        with mock.patch.object(grants, "mint_session_grant", side_effect=capture_mint), \
             mock.patch.object(dispatch, "cli_argv", return_value=silent):
            stalled = dispatch.dispatch(self.card["id"], workspace=self.slug,
                                         first_output_seconds=0.1)
        self.assertFalse(stalled["ok"])
        self.assertTrue(stalled.get("detail", "").find("produced no output") >= 0)
        self.assertEqual(1, len(minted))
        self._assert_retired(minted[-1])
        self.assertTrue(dispatch.read_run_record(self.slug, self.card["id"])["grant_revoked"])

        card = board.create_task(title="Fail to launch", workspace=self.slug,
                                 agent="opencode")
        before = len(minted)
        child_argv = self._child_argv("pass")
        original_popen = dispatch.subprocess.Popen

        def fail_agent_spawn(argv, *args, **kwargs):
            if list(argv) == child_argv:
                raise OSError("spawn failed")
            return original_popen(argv, *args, **kwargs)

        with mock.patch.object(grants, "mint_session_grant", side_effect=capture_mint), \
             mock.patch.object(dispatch, "cli_argv", return_value=child_argv), \
             mock.patch.object(dispatch.subprocess, "Popen", side_effect=fail_agent_spawn):
            failed = dispatch.dispatch(card["id"], workspace=self.slug)
        self.assertFalse(failed["ok"])
        self.assertIn("spawn failed", failed["detail"])
        self.assertEqual(before + 1, len(minted), failed)
        self._assert_retired(minted[-1])

    def test_coordination_end_revokes_matching_session_grant(self):
        code = "import time; print('started', flush=True); time.sleep(30)"
        with mock.patch.object(dispatch, "cli_argv", return_value=self._child_argv(code)):
            result = dispatch.dispatch(self.card["id"], workspace=self.slug,
                                       wait=False, first_output_seconds=2)
        try:
            self.assertTrue(result["ok"], result)
            grant_id = result["session_grant_id"]
            with mock.patch.dict(os.environ, {"BRAIN_AGENT": "opencode"}):
                taskless = coordination.start(agent="opencode", workspace=self.slug,
                                               project=self.slug, task="Ad hoc work")
                coordination.end(taskless["id"], workspace=self.slug)
                self.assertTrue(grants.find_session_grant(grant_id)[0])
                ended = coordination.end(result["session_id"], workspace=self.slug)

            self.assertEqual(self.card["id"], ended["task_id"])
            self._assert_retired(grant_id)
        finally:
            daemon._kill_pid(result.get("pid"))

    def test_maintenance_sweep_retires_expired_session_grants(self):
        ok, payload = grants.mint_session_grant(
            "opencode", "tester", self.slug, self.card["id"])
        self.assertTrue(ok, payload)
        grant_id = payload["grant"]["grant_id"]
        record, path = grants.find_session_grant(grant_id)
        unsigned = dict(record)
        unsigned.pop(attest.ATTEST_FIELD, None)
        unsigned["expires"] = grants._plus(grants._stamp(), -60)
        path.write_text(json.dumps(attest.sign(unsigned), indent=2), encoding="utf-8")

        maintenance.sweep(workspace=self.slug, quiet=True)

        self._assert_retired(grant_id)


if __name__ == "__main__":
    unittest.main()
