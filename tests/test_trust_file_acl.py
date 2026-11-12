# -*- coding: utf-8 -*-
"""The engine's private files are sealed with the platform's real authority.

W1d: os.chmod(0o600) is a read-only-attribute no-op on nt, so every secret under
.trust/ inherited the vault's DACL — Users read, Authenticated Users (and the
Codex sandbox groups) modify, on files the docstring calls "local-only". The
seal contract is asserted through `paths.is_owner_private`, the product's own
verification: on nt that means an explicit DACL with exactly one ACE for the
current user, nothing inherited; on posix it means mode 0o600. No assertion
branches on platform — the only branch is fixture-level class selection at the
bottom of this file.
"""

import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import tests.harness as h
from brain import attest, http
from brain.paths import VAULT, dacl_entries, is_owner_private, seal_private


def secret_path(name: str) -> Path:
    path = VAULT / ".trust" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def leaked_fixture(name: str) -> Path:
    """A pre-existing secret the way the deployed vault has it: content, but
    whatever DACL the parent directory hands down (i.e. not sealed)."""
    path = secret_path(name)
    path.write_text("leaked-pre-rotation-token\n", encoding="utf-8")
    return path


class TestSealPrivate(unittest.TestCase):
    """The platform-neutral seal contract: runs unchanged on Linux."""

    def setUp(self):
        h.reset_vault()

    def test_fixture_starts_unsealed(self):
        # The red half of the card: an existing .trust file is NOT owner-only
        # before the seal touches it — on this host it inherited the vault's
        # DACL (Users read, Authenticated Users modify). Fails before W1d.
        ok, why = is_owner_private(leaked_fixture("http-token"))
        self.assertFalse(ok, why)

    def test_seal_makes_file_owner_only(self):
        path = leaked_fixture("http-token")
        seal_private(path)
        ok, why = is_owner_private(path)
        self.assertTrue(ok, why)

    def test_sealed_file_is_still_readable_by_its_owner(self):
        # A seal that locks out the creator is a broken build, not a secure one.
        path = leaked_fixture("http-token")
        seal_private(path)
        self.assertEqual("leaked-pre-rotation-token",
                         path.read_text(encoding="utf-8").strip())

    def test_second_seal_is_idempotent_and_changes_nothing(self):
        path = leaked_fixture("http-session")
        seal_private(path)
        before = path.read_bytes()
        seal_private(path)
        ok, why = is_owner_private(path)
        self.assertTrue(ok, why)
        self.assertEqual(before, path.read_bytes())

    def test_persisted_secret_seals_the_existing_file_without_rotating(self):
        # The deployed vault's real situation: both secrets exist already. The
        # early return used to mean a create-time-only fix never reached them.
        path = leaked_fixture("http-token")
        self.assertEqual("leaked-pre-rotation-token",
                         http._persisted_secret("http-token"))
        ok, why = is_owner_private(path)
        self.assertTrue(ok, why)

    def test_ensure_token_seals_the_token_it_creates(self):
        value = http.ensure_token()
        path = secret_path("http-token")
        ok, why = is_owner_private(path)
        self.assertTrue(ok, why)
        self.assertEqual(value, path.read_text(encoding="utf-8").strip())

    def test_bootstrap_attest_key_is_sealed_and_pub_is_not(self):
        self.assertTrue(attest.ensure_bootstrap_keypair())
        ok, why = is_owner_private(VAULT / ".trust" / "attest.key")
        self.assertTrue(ok, why)
        # Left alone on purpose: a public key is public; sealing it would only
        # suggest the fingerprint file is somehow sensitive.
        self.assertFalse(is_owner_private(VAULT / ".trust" / "attest.pub")[0])


class TestSealedTokenGatesMutation(unittest.TestCase):
    """Behavioural evidence on a real serve, against a gated endpoint.

    GET /api/session returns 200 unconditionally, so it proves nothing about
    the credential. POST /api/claims goes through `_mutation_authorized` ->
    `ensure_token()`: the sealed token authorises (the owner is not locked
    out) and the pre-rotation token — the value an attacker may have copied —
    is refused with 401.
    """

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
        self.slug = h.fresh_workspace("trust-acl")
        leaked_fixture("http-token")

    def _post_claim(self, token):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/claims",
            data=json.dumps({"text": "sealed seal", "workspace": self.slug,
                             "source": "test"}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()

    def rotate(self, new_value):
        """What the engine did once on 2026-11-06: write the new value, seal."""
        path = secret_path("http-token")
        path.write_text(new_value + "\n", encoding="utf-8")
        seal_private(path)

    def test_leaked_token_refused_after_rotation_but_not_before(self):
        old = "leaked-pre-rotation-token"
        fresh = "fresh-rotated-token"

        status, _ = self._post_claim(old)
        self.assertEqual(200, status)
        # Sealed on the way in by _persisted_secret's repair-on-read, and the
        # credential itself is untouched by the seal.
        ok, why = is_owner_private(secret_path("http-token"))
        self.assertTrue(ok, why)

        self.rotate(fresh)

        status, body = self._post_claim(old)
        self.assertEqual(401, status)
        self.assertIn("bearer token required", body.get("error", ""))
        status, _ = self._post_claim(fresh)
        self.assertEqual(200, status)


if os.name == "nt":
    # Fixture-level selection only: this byte-level DACL evidence has no
    # meaning on posix (there `is_owner_private` reads the mode), and the
    # assertion strength of the classes above is identical on every platform.
    class TestDaclShapeOnNt(unittest.TestCase):
        """What the seal actually wrote, read through the same security API
        the product used: exactly the current user, nothing inherited."""

        def setUp(self):
            h.reset_vault()

        def test_seal_wrote_exactly_one_explicit_ace_for_the_current_user(self):
            from brain.paths import _current_user_sid
            path = leaked_fixture("http-token")
            seal_private(path)
            entries = dacl_entries(path)
            self.assertEqual(1, len(entries), entries)
            sid, mask, inherited = entries[0]
            self.assertEqual(_current_user_sid(), sid)
            self.assertFalse(inherited)
            self.assertEqual(0x001F01FF, mask & 0x001F01FF)


if __name__ == "__main__":
    unittest.main()
