# -*- coding: utf-8 -*-
"""Tests for workspace cockpit plumbing and portable export/import bundles.

spec-20261112-1f8063 (Phase 4 / Task 4).
"""

import tests.harness as h
import json
import threading
import unittest
import urllib.request
import urllib.error

from brain import board, coordination, evidence, http, knowledge, store


class TestWorkspaceCockpitAndExportImport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = h.TrackedHTTPServer(("127.0.0.1", 0), http.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def tearDown(self):
        h.drain(self.server)

    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("ws-cockpit")
        trust = h.VAULT / ".trust"
        trust.mkdir(parents=True, exist_ok=True)
        (trust / "http-token").write_text("test-token\n", encoding="utf-8")

        # Create sample data in workspace
        self.card = board.create_task(
            title="Cockpit Task",
            workspace=self.slug,
            agent="opencode",
            files="brain/http.py",
        )
        self.claim = knowledge.add(
            text="Cockpit plumbing is verified locally",
            source="test_export_import",
            workspace=self.slug,
        )

    def _url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def _get(self, path):
        req = urllib.request.Request(self._url(path), method="GET")
        try:
            with urllib.request.urlopen(req) as resp:
                data = resp.read().decode("utf-8")
                return resp.status, json.loads(data) if "application/json" in resp.headers.get("Content-Type", "") else data
        except urllib.error.HTTPError as exc:
            data = exc.read().decode("utf-8")
            return exc.code, json.loads(data) if "application/json" in exc.headers.get("Content-Type", "") else data

    def _post(self, path, payload):
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self._url(path), data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer test-token"})
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()

    def test_cockpit_endpoint_returns_backend_truth(self):
        status, data = self._get(f"/api/workspace/cockpit?workspace={self.slug}&task={self.card['id']}")
        self.assertEqual(200, status)
        self.assertEqual("canonical_engine", data["provenance"])
        self.assertTrue(data["freshness"])
        self.assertEqual(self.slug, data["workspace"])
        self.assertIsNotNone(data["task"])
        self.assertEqual(self.card["id"], data["task"]["id"])

        # Check diff and logs fields exist
        self.assertIn("diff", data)
        self.assertIn("logs", data)

        # Honest capability reporting for terminal preview
        self.assertFalse(data["terminal_preview"]["supported"])
        self.assertIn("not supported", data["terminal_preview"]["reason"])

        # Claims and evidence
        self.assertIsInstance(data["claims"], list)
        self.assertTrue(any(c["id"] == self.claim["id"] for c in data["claims"]))

    def test_workspace_diff_endpoint(self):
        status, data = self._get(f"/api/workspace/diff?workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertEqual("canonical_engine", data["provenance"])
        self.assertIn("diff", data)

    def test_export_import_roundtrip(self):
        # 1. Export workspace bundle
        status, bundle = self._get(f"/api/workspace/export?workspace={self.slug}")
        self.assertEqual(200, status)
        self.assertEqual("1.0", bundle["metadata"]["version"])
        self.assertEqual(self.slug, bundle["metadata"]["workspace"])
        self.assertIn("records", bundle)

        # 2. Prepare target fresh workspace
        target_ws = h.fresh_workspace("ws_imported")

        # 3. Import bundle into target workspace
        status, result = self._post("/api/workspace/import", {
            "bundle": bundle,
            "target_workspace": target_ws,
        })
        self.assertEqual(200, status)
        self.assertTrue(result["success"])
        self.assertTrue(result["ok"])
        self.assertEqual(target_ws, result["target_workspace"])
        self.assertGreaterEqual(result["imported_counts"]["tasks"], 1)
        self.assertGreaterEqual(result["imported_counts"]["claims"], 1)

        # 4. Verify target workspace state
        imported_tasks = store.all_records("tasks", [target_ws])
        self.assertEqual(1, len(imported_tasks))
        self.assertEqual("Cockpit Task", imported_tasks[0]["fm"]["title"])
        self.assertEqual(target_ws, imported_tasks[0]["fm"]["workspace"])

        imported_claims = store.all_records("claims", [target_ws])
        self.assertEqual(1, len(imported_claims))
        self.assertEqual("Cockpit plumbing is verified locally", imported_claims[0]["fm"]["claim"])
        self.assertEqual(target_ws, imported_claims[0]["fm"]["workspace"])

    def test_cli_export_and_import(self):
        target_ws = h.fresh_workspace("ws-cli-imp")
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            bundle_file = str(Path(td) / "bundle.json")
            # Test CLI export
            code, out, err = h.run("export", "-w", self.slug, "--output", bundle_file)
            self.assertEqual(0, code)
            self.assertTrue(Path(bundle_file).is_file())
            content = json.loads(Path(bundle_file).read_text(encoding="utf-8"))
            self.assertEqual("1.0", content["metadata"]["version"])
            self.assertGreaterEqual(len(content["records"].get("tasks", [])), 1)

            # Test CLI import
            code_imp, out_imp, err_imp = h.run("import", "-w", target_ws, bundle_file)
            self.assertEqual(0, code_imp)
            self.assertIn(target_ws, out_imp)

            # Check target records
            tasks = store.all_records("tasks", [target_ws])
            self.assertEqual(1, len(tasks))
            self.assertEqual("Cockpit Task", tasks[0]["fm"]["title"])


if __name__ == "__main__":
    unittest.main()
