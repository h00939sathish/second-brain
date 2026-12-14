# -*- coding: utf-8 -*-
"""Phase 2: local role-scoped ECC bundles and `brain://session/ecc.md`."""

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import tests.harness as h  # must redirect vault before brain imports
from brain import ecc, grants, http

REPO_ROOT = Path(__file__).resolve().parents[1]
ROLE_FILES = ("orchestrator", "planner", "builder", "reviewer", "tester")


class TestEccBundles(unittest.TestCase):
    def test_manifest_and_every_bundle_validate(self):
        self.assertEqual([], ecc.validate_bundles())
        manifest = ecc.load_manifest()
        self.assertEqual(set(ROLE_FILES), set(manifest["roles"]))
        self.assertEqual(1600, manifest["max_chars"])
        for role in ROLE_FILES:
            entry = manifest["roles"][role]
            self.assertEqual(f"ecc/roles/{role}.md", entry["file"])
            self.assertEqual(1600, entry["max_chars"])
            self.assertTrue(entry["skills"], role)
            self.assertNotIn("*", entry["skills"], "no role may load every skill")
            text = (REPO_ROOT / entry["file"]).read_text(encoding="utf-8")
            self.assertLessEqual(len(text), entry["max_chars"], role)

    def test_role_markdown_is_role_scoped_and_aliased(self):
        self.assertEqual("planner", ecc.canonical_role("lead"))
        self.assertEqual("tester", ecc.canonical_role("qa"))
        self.assertEqual("orchestrator", ecc.canonical_role("operator"))
        self.assertEqual("", ecc.canonical_role("nonsense"))

        builder = ecc.role_markdown("builder")
        reviewer = ecc.role_markdown("reviewer")
        self.assertNotEqual(builder, reviewer)
        for skill in ecc.load_manifest()["roles"]["builder"]["skills"]:
            self.assertIn(skill, builder)
        self.assertIn("test-driven-development", builder)
        self.assertNotIn("security-review", builder)
        self.assertIn("security-review", reviewer)
        self.assertIn("# Builder", builder)
        self.assertIn("# Reviewer", reviewer)

        unknown = ecc.role_bundle("nonsense")
        self.assertEqual([], unknown["skills"])
        self.assertIn("No role-specific ECC bundle", unknown["markdown"])

    def test_manifest_cache_keys_on_file_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ecc"
            (root / "roles").mkdir(parents=True)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({"max_chars": 1600, "roles": {}}),
                                encoding="utf-8")
            first = ecc.load_manifest(root)
            self.assertIs(first, ecc.load_manifest(root))  # warm read, no reparse
            manifest.write_text(json.dumps({"max_chars": 900, "roles": {}}),
                                encoding="utf-8")
            self.assertEqual(900, ecc.load_manifest(root)["max_chars"])
            errors = ecc.validate_bundles(root)
            self.assertTrue(any("missing role" in item for item in errors), errors)

    def test_bundles_resolve_from_repo_not_the_active_vault(self):
        self.assertEqual(REPO_ROOT / "ecc", ecc.ecc_dir())
        self.assertEqual("builder", ecc.role_bundle("builder")["role"])
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"SECOND_BRAIN_ECC_DIR": tmp}):
                self.assertEqual(Path(tmp).resolve(), ecc.ecc_dir())


class TestEccFixedResource(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = h.TrackedHTTPServer(("127.0.0.1", 0), http.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        h.reset_vault()
        self.workspace = h.fresh_workspace("ecc")
        ok, payload = grants.mint_session_grant(
            "opencode", "builder", self.workspace, "t-20261214-ecc001")
        self.assertTrue(ok, payload)
        self.builder_token = payload["token"]
        ok, payload = grants.mint_session_grant(
            "agy", "reviewer", self.workspace, "t-20261214-ecc002")
        self.assertTrue(ok, payload)
        self.reviewer_token = payload["token"]

    def tearDown(self):
        h.drain(self.server)

    def _request(self, path, payload=None, token=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.server.server_address[1]}{path}",
            data=data, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                raw = response.read().decode("utf-8")
                if "json" in response.headers.get("Content-Type", ""):
                    return response.status, json.loads(raw) if raw else None
                return response.status, raw
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            exc.close()
            return exc.code, json.loads(raw) if raw else None

    def _rpc(self, message, token):
        status, body = self._request("/mcp", message, token)
        self.assertEqual(200, status, body)
        return body

    def _read(self, uri, token):
        body = self._rpc({"jsonrpc": "2.0", "id": 1, "method": "resources/read",
                          "params": {"uri": uri}}, token)
        return body["result"]["contents"][0]["text"]

    def test_resources_list_has_nine_fixed_uris_with_ttl(self):
        body = self._rpc({"jsonrpc": "2.0", "id": 1, "method": "resources/list"},
                         self.builder_token)
        resources = body["result"]["resources"]
        self.assertEqual(9, len(resources))
        self.assertTrue(all("ttlMs" in item["_meta"] for item in resources))
        by_uri = {item["uri"]: item for item in resources}
        self.assertEqual(10000, by_uri["brain://session/ecc.md"]["_meta"]["ttlMs"])
        self.assertEqual("text/markdown",
                         by_uri["brain://session/ecc.md"]["mimeType"])

    def test_ecc_resource_renders_the_active_role(self):
        builder = self._read("brain://session/ecc.md", self.builder_token)
        reviewer = self._read("brain://session/ecc.md", self.reviewer_token)
        self.assertIn("# ECC: builder", builder)
        self.assertIn("test-driven-development", builder)
        self.assertNotIn("security-review", builder)
        self.assertIn("# ECC: reviewer", reviewer)
        self.assertIn("security-review", reviewer)
        self.assertNotIn("python-testing-patterns", reviewer)
        self.assertNotEqual(builder, reviewer)

    def test_brief_points_at_ecc_and_http_brief_stays_compact(self):
        brief = self._read("brain://session/BRIEF.md", self.builder_token)
        self.assertIn("brain://session/ecc.md", brief)
        for fmt in ("claude", "codex", "antigravity", "plain"):
            status, body = self._request(
                f"/api/session/brief?format={fmt}", token=self.builder_token)
            self.assertEqual(200, status, body)
            text = (body["hookSpecificOutput"]["additionalContext"]
                    if fmt in ("claude", "codex")
                    else body["systemMessage"] if fmt == "antigravity" else body)
            self.assertLessEqual(len(text), 550, fmt)
            self.assertIn("brain://session/ecc.md", text, fmt)
            self.assertLessEqual(len(text.splitlines()), 6, fmt)


if __name__ == "__main__":
    unittest.main()
