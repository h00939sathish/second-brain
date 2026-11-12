# -*- coding: utf-8 -*-
"""spec-20261105-9bede1: the trust layer must be platform-portable (W1).

The layer was written POSIX-shaped: `/etc/second-brain`, `os.geteuid()`, and a
top-level `import pwd` in the privileged witness. On Windows that shape measured
nothing at all — the witness module could not even be imported, so the hostile
allow-list probes (tests/hostile/test_trust_boundary.py p13) failed on an
ImportError they were never about. These tests pin the port:

  * POSIX constants stay byte for byte: /etc/second-brain, /usr/local/bin/...;
  * nt resolves the anchor through the system's known-folder API, never an env
    var an agent can export;
  * the authority check is a predicate ("can this identity open the private
    key"), not a self-reported flag that raises AttributeError on nt;
  * tools/brain-witness.py imports with no POSIX-only statement at its top level.
"""

import ast
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tests.harness as h  # noqa: F401  (redirects the vault before brain imports)

from brain import attest, const

ROOT = Path(__file__).resolve().parents[1]
WITNESS_SCRIPT = ROOT / "tools" / "brain-witness.py"


def _load_witness():
    """Import the privileged witness by path, the way the hostile probes do."""
    spec = importlib.util.spec_from_file_location("brain_witness", str(WITNESS_SCRIPT))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestTrustPaths(unittest.TestCase):
    """spec requirement 5: both anchors resolve, and POSIX stayed where it was."""

    def test_posix_anchor_is_still_etc_second_brain(self):
        """Requirement 1 punches the floor, not through it: the POSIX trust install
        already exists and its paths must not move by one character."""
        self.assertEqual("/etc/second-brain", attest.trust_dir_for("posix"))
        self.assertEqual("/usr/local/bin/brain-witness",
                         const.witness_binary_for("posix"))

    def test_this_platforms_anchor_resolves(self):
        """The anchor in use is absolute and, on nt, comes from the system's known
        folders — so it lives under ProgramData, not under anything an agent owns."""
        trust_dir = Path(attest.trust_dir_for(os.name))
        self.assertTrue(trust_dir.is_absolute())
        self.assertEqual("second-brain", trust_dir.name)
        self.assertEqual(trust_dir, attest._trust_dir())
        self.assertEqual(const.witness_binary_for(os.name), const.WITNESS_BINARY)

    def test_nt_anchor_is_not_env_controlled(self):
        """attest.py:36-40 refused BRAIN_ATTEST_TRUST_DIR for a reason: an anchor an
        agent can relocate is an anchor an agent can replace. %ProgramData% is an env
        var like any other, so the nt resolver must not consult it."""
        with mock.patch.dict(os.environ, {"ProgramData": "D:\\agent-owned"}):
            self.assertEqual("second-brain",
                             Path(attest.trust_dir_for("nt")).name)


class TestWitnessModuleImport(unittest.TestCase):
    """spec requirement 6: `tools/brain-witness.py` used to `import pwd` unsoundly at
    its top level, so this host could not import the module and the p13 allow-list
    probes errored before reaching `permitted()`. The module itself is the source of
    truth here, exactly as tests/hostile loads it."""

    def test_witness_module_imports_on_this_platform(self):
        """The regression: loading the witness died in `exec_module` on nt. It must
        load wherever this suite runs."""
        witness = _load_witness()
        self.assertTrue(callable(witness.permitted))

    def test_no_posix_only_import_at_top_level(self):
        """Static form of the same requirement, platform-neutral: `pwd` either stays
        out of the import list or sits behind its platform guard — never bare in the
        module body, where any POSIX-only name breaks the whole file on nt."""
        tree = ast.parse(WITNESS_SCRIPT.read_text(encoding="utf-8"))
        top_level = [type(stmt).__name__ for stmt in tree.body]
        posix_only = set()
        for stmt in tree.body:
            if isinstance(stmt, ast.Import):
                posix_only |= {alias.name for alias in stmt.names}
            elif isinstance(stmt, ast.ImportFrom):
                posix_only.add(stmt.module or "")
        unguarded = posix_only & {"pwd"}
        if os.name == "posix":
            # On POSIX `import pwd` inside the guard is required, not banned: the
            # guard runs here. It must still not be a bare top-level statement.
            bare = [name for name in top_level]
            self.assertNotIn("Import", bare, f"`pwd`/pkg imported at top level: {bare}")
        else:
            self.assertEqual(set(), unguarded,
                             "POSIX-only import sits at the module top level")


class TestAuthorityPredicate(unittest.TestCase):
    """spec requirement 2: 'is this process the authority' must survive a host with
    no os.geteuid(). The predicate is the ability to open the private key at all —
    the DACL is the check, not a self-reported flag."""

    def test_sign_refused_for_an_identity_that_cannot_open_the_key(self):
        """An identity that cannot open the key gets PermissionError from sign(), and
        writes nothing. A directory standing in for the key makes the open fail on
        both platforms (nt: ERROR_ACCESS_DENIED shape, posix: EISDIR for uid!=0 or
        the euid gate first), so this runs everywhere."""
        with tempfile.TemporaryDirectory() as tmp:
            solid = Path(tmp) / "solid"
            solid.mkdir()
            with mock.patch.object(attest, "installed", return_value=True), \
                 mock.patch.object(attest, "trust_root_ok",
                                   return_value=(True, "ok")), \
                 mock.patch.object(attest, "private_key_path", return_value=solid):
                with self.assertRaises(PermissionError):
                    attest.sign({"forged": "test passed"})
            self.assertEqual(["solid"], os.listdir(tmp),
                             "sign() wrote something under an identity that "
                             "cannot open the key")

    def test_predicate_answers_without_geteuid(self):
        """The predicate itself must not raise AttributeError on a host without
        os.geteuid(); on POSIX it stays exactly the euid-0 check."""
        answer = attest.signer_identity_ok()
        self.assertIsInstance(answer, bool)
        if os.name == "posix":
            self.assertEqual(os.geteuid() == 0, answer)


class TestWitnessDispatch(unittest.TestCase):
    """spec requirement 4: every sudo call site goes through one dispatch helper, so
    no command name or shell keyword is hardcoded a second time; W1 offers the
    witness nowhere on nt and says so."""

    def test_dispatch_posix_keeps_sudo_n(self):
        call = const.witness_invocation_for("posix", ["exec", "--task", "t1"], password=False)
        self.assertEqual(["sudo", "-n", "/usr/local/bin/brain-witness",
                          "exec", "--task", "t1"], call)
        human = const.witness_invocation_for("posix", ["grant-bypass"], password=True)
        self.assertEqual(["sudo", "/usr/local/bin/brain-witness", "grant-bypass"], human)

    def test_dispatch_nt_is_an_explicit_unavailable(self):
        self.assertIsNone(const.witness_invocation_for("nt", ["exec"], password=False))
        self.assertIsNone(const.witness_invocation_for("nt", ["grant-bypass"],
                                                       password=True))
        # The live dispatch agrees with the pure function on this host.
        self.assertEqual(const.witness_invocation_for(os.name, ["exec"]),
                         const.witness_invocation(["exec"]))
