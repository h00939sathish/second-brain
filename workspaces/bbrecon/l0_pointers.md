# Second Brain — workspace bbrecon (2026-11-12T06:27:36Z)
# Start here: `brain brief` | `brain start --agent <you> --files ...` | `brain recall "..."`

## Board (done: 6)

## Recent context
- [qoder] ## Verification Report — Task 4 (discovery degradation visibility) + Step 6b (bbrecon)
- [agy] Task 4 Step 6b complete: test_support.py configured for utf-8 stdout/stderr; all 7 test… (bbrecon)
- [unknown] ## Task 4 verification - DEFECT FOUND in qoder's pinned test (not in agy's build) (bbrecon)

## Knowledge — bbrecon (9)
- No working Linux runner on this host: wsl -d Ubuntu fails with ERROR_PATH_NOT_FOUND (ext4.vhdx missing), no kali-linux distro registered… [[20261111-00b79f]]
- Recon state-file split-brain: weekly_rescan.py:57 uses m.state_file(domain) -> subs_acronis_com.txt while multi_program_monitor.py:22 uses… [[20261111-14f2dc]]
- brain/evidence.py:247 spawns receipt children with stdout redirected to a binary file and no env override, so the child inherits the… [[20261111-743eeb]]
- On Windows, pathlib.Path.write_text emits CRLF (text mode, newline=None). Any expected-content hash for a generated file must be computed… [[20261111-55f3a2]]
- Playwright 1.58.0 route_web_socket handler calling WebSocketRoute.close() HANGS INDEFINITELY when the socket was never connected to a… [[20261111-2b0e3e]]
- Throttling Playwright's page.route handler with time.sleep does NOT bound wire arrival rate. Measured on the real web_capture.capture… [[20261111-09671d]]
- Recon state files can never shrink: multi_program_monitor.py:73 merged=sorted(current|known) and weekly_rescan.py:60 merged=known|current… [[20261111-fdc2e7]]
- An agent's prose test report can fabricate plausible test names while its underlying runs are genuine. Verify by reading the receipt's… [[20261111-c5ab90]]
- Headless Chromium (Playwright chromium-1208, launch(headless=True), no extra args) opens NO speculative connections to link targets: a… [[20261111-a44e31]]

## Shared truth — from `global` (28)
- … and 28 more — run `brain recall "<question>"`
