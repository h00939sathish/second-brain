# P0 audit I — lock lifecycle race on Windows (t-20261105-7916a1, spec-20261105-7098cb)

## RED — variance, tests.test_http_same_origin alone, three consecutive runs (before fix)

Run 1: Ran 5 tests in 1.879s — FAILED (errors=1)
Run 2: Ran 5 tests in 1.317s — FAILED (errors=2)
Run 3: Ran 5 tests in 0.991s — FAILED (errors=3)

Every error was in setUp:
  File "tests/harness.py", line 39, in reset_vault -> child.unlink()
  PermissionError [WinError 32] ... 'C:\\Users\\h0093\\AppData\\Local\\Temp\\brain-tests-XXXX\\.lock'
(harness.py line 39 is pre-edit line numbering in the current tree.)

## Holder analysis

- brain/paths.py FileLock holds `.lock` open (`self._fh = open(path, 'r+b')`) for the whole
  mutation and only closes it in `__exit__` -> `_close()`.
- All four HTTP test classes (test_http, test_http_lock, test_http_security,
  test_http_same_origin) kept one ThreadingHTTPServer alive across the class; check-files
  confirmed no other leases, socketserver.TreadingMixIn: `daemon_threads = True` means
  handler threads are NEVER tracked and server_close() does not join them
  (verified against C:\Python314\Lib\socketserver.py in this interpreter).
- So a handler thread from test N could still be finishing a mutation (holding .lock open),
  after its client had the response, when test N+1's setUp reset the vault. On POSIX the
  unlink wins; on Windows it raises WinError 32 — why the race only shows on this host.
- Secondary holder in test_http_lock: `_holder()`'s `release_holder` cleanup did
  `release.set(); proc.join(3)` with no liveness check, so a multiprocessing child that
  missed the 3 s join would keep `.lock` open into the next setUp.

## Fix — ownership, not swallowing

- tests/harness.py: added `TrackedHTTPServer` (http.ThreadingHTTPServer with
  `daemon_threads = False`, so every handler thread is registered in the stdlib
  `_threads` registry) and `drain(server)`, which joins every registered handler thread.
- Each of the four HTTP test classes: server built as `h.TrackedHTTPServer`, `tearDown`
  calls `h.drain(self.server)` (so handlers are joined BEFORE the next setUp resets),
  tearDownClass keeps shutdown() + server_close() (which now joins any stragglers).
- test_http_lock.py `release_holder()`: after join(3),terminate()+join() any child still
  alive, so the holder is provably dead before the next unlink.
- No assertion changed, no skip added, no try/except around unlink.

## After — stability

tests.test_http_same_origin alone, three consecutive runs: OK, OK, OK (5 tests each).
tests.test_http_lock alone: OK (5 tests). tests.test_http tests.test_http_lock
tests.test_http_security tests.test_http_same_origin: 22 tests, 1 error (see note).

Note on that 1 error (NOT a lifecycle issue): `tests.test_http.
test_agents_derives_running_presence_and_detail` calls `coordination.start(agent="qoder",
...)`, and board.may_speak_for (brain/board.py:290, ownership hardening owned elsewhere)
refuses it because MY persistent shell still had BRAIN_AGENT=opencode exported when that
particular run happened. With the seat env cleared (like the other seats' runs) the error
does not occur; board.py is leased to t-20261105-ec4915 territory and unchanged by me.

### Full discover, twice in the same tree, BRAIN_AGENT cleared

Run 1: Ran 347 tests in 166.982s — FAILED (failures=8, errors=4, expected failures=1)
Run 2: Ran 347 tests in 167.607s — FAILED (failures=8, errors=4, expected failures=1)

Same counts twice. Baseline variance before the fix: 342/8/9 (qoder) vs 347/7/15 (agy).

Remaining errors, all pre-existing and owned elsewhere (mentioned, not fixed):
- 3x ERROR tests.hostile.test_trust_boundary TestP13WitnessAllowList — 'No module named
  pwd' on Windows (t-20261105-346723 territory).
- 1x ERROR tests.test_agents ConfigWriters.test_codex_section_replacement_leaves_no_
  duplicate_table — TOML decode (t-20261105-ec4915 territory).
- The 8 failures (3 hostile P8/P10/P11, 2 test_agents, 1 test_dispatch, 1
  tests_knowledge) are unchanged from seat baselines and contain no WinError 32.

Leases respected: brain/agents.py (t-20261105-ec4915) and brain/evidence.py
(t-20261105-346723) untouched; brain/http.py untouched. Files changed: tests/harness.py,
tests/test_http.py, tests/test_http_security.py, tests/test_http_lock.py,
tests/test_http_same_origin.py.
