# -*- coding: utf-8 -*-
"""Phase 3 witness verbs: attest-decision and mint-council-mandate over the real pipe."""

import json
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import tests.harness as h
from brain import attest, grants, paths, service, witness

from tests.test_council_mandates import (_authorized_decision, _write_topology)


@unittest.skipUnless(sys.platform == "win32",
                     "named pipe witness service is Windows-only")
class WitnessCouncilVerbs(unittest.TestCase):
    def setUp(self):
        h.reset_vault()
        self.slug = h.fresh_workspace("witness-council")
        _write_topology(self.slug)
        self.vault = Path(paths.VAULT).resolve()
        self.tid, self.decision = _authorized_decision(self.slug)
        self.pipe = r"\\.\pipe\test-witness-council-" + uuid.uuid4().hex[:8]
        self.stop_event = threading.Event()
        self.thread = threading.Thread(
            target=service.run_pipe_server,
            kwargs={"pipe_name": self.pipe, "stop_event": self.stop_event,
                    "vault_dir": self.vault},
            daemon=True,
        )
        self.thread.start()
        time.sleep(0.2)

    def tearDown(self):
        self.stop_event.set()
        try:
            witness.transact({"action": "ping"}, pipe_name=self.pipe, timeout=0.2)
        except Exception:
            pass

    def _decision_path(self):
        return self.vault / "workspaces" / self.slug / "deliberation" / self.tid / "decision.json"

    def test_attest_then_mint_round_trip(self):
        path = self._decision_path()
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("attestation", None)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        self.assertEqual(attest.UNSIGNED, attest.verify(data))

        resp = witness.transact({"action": "attest-decision", "workspace": self.slug,
                                 "task_id": self.tid,
                                 "decision_id": self.decision["decision_id"]},
                                pipe_name=self.pipe, timeout=10.0)
        self.assertEqual("ok", resp.get("status"), resp)
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(attest.VERIFIED, attest.verify(on_disk))

        resp = witness.transact({"action": "mint-council-mandate", "workspace": self.slug,
                                 "decision_id": self.decision["decision_id"],
                                 "seat": "qoder", "role": "orchestrator",
                                 "source": "qoder", "target": "agy", "ttl_seconds": 300},
                                pipe_name=self.pipe, timeout=10.0)
        self.assertEqual("ok", resp.get("status"), resp)
        self.assertEqual(attest.VERIFIED, attest.verify(resp["mandate"]))
        rec, _ = grants.find_mandate("qoder", "qoder", "agy", self.tid,
                                     "orchestrator", self.slug)
        self.assertIsNotNone(rec)

    def test_mint_verb_refuses_unattested_decision(self):
        path = self._decision_path()
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("attestation", None)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        resp = witness.transact({"action": "mint-council-mandate", "workspace": self.slug,
                                 "decision_id": self.decision["decision_id"],
                                 "seat": "qoder", "role": "orchestrator",
                                 "source": "qoder", "target": "agy", "ttl_seconds": 300},
                                pipe_name=self.pipe, timeout=10.0)
        self.assertEqual("error", resp.get("status"))
        self.assertIn("not witness-attested", resp.get("error", ""))

    def test_mint_verb_refuses_unpinned_policy(self):
        with mock.patch.object(attest, "installed", return_value=True):
            resp = witness.transact(
                {"action": "mint-council-mandate", "workspace": self.slug,
                 "decision_id": self.decision["decision_id"],
                 "seat": "qoder", "role": "orchestrator",
                 "source": "qoder", "target": "agy", "ttl_seconds": 300},
                pipe_name=self.pipe, timeout=10.0)
        self.assertEqual("error", resp.get("status"), resp)
        self.assertIn("not operator-pinned", resp.get("error", ""))
        rec, _ = grants.find_mandate("qoder", "qoder", "agy", self.tid,
                                     "orchestrator", self.slug)
        self.assertIsNone(rec)
