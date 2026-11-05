import json
import re
import urllib.error
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

VAULT = Path(r"D:\projects\second-brain")
TOKEN = (VAULT / ".trust" / "http-token").read_text(encoding="utf-8").strip()
API = "http://127.0.0.1:8000"
UI = "http://localhost:3000"
SHOT_DIR = VAULT / "workspaces" / "second-brain" / "logs" / "audit-A-t-20261105-0d0285"
results = []


def check(name, got, want):
    ok = got == want
    results.append((name, ok, f"got={got} want={want}"))
    print(("PASS " if ok else "FAIL ") + name + f" -> {got} (want {want})")


def post(path, body, token=None, origin=None, method="POST"):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if origin:
        req.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return f"ERR {exc!r}", ""


task = {"id": f"t-verify-{abs(hash(TOKEN)) % 9999:04d}", "title": "auth matrix probe",
        "workspace": "second-brain", "project": "second-brain", "agent": "qoder",
        "status": "backlog", "spec_id": "spec-20261105-67dc94"}

print("== curl-equivalent auth matrix ==")
check("no token -> 401", post("/api/tasks", task)[0], 401)
check("bad token -> 401", post("/api/tasks", task, token="wrong")[0], 401)
check("good token + foreign Origin -> 403",
      post("/api/tasks", task, token=TOKEN, origin="https://evil.example")[0], 403)
status, _ = post("/api/tasks", {**task, "title": "local cli no origin"}, token=TOKEN)
check("good token + no Origin -> 200", status, 200)
status, _ = post("/api/tasks", task, token=TOKEN, origin="http://localhost:3000")
check("good token + same-origin -> 200", status, 200)
status, _ = post("/api/tasks/verify-nosuch/terminate", {}, token=TOKEN, method="DELETE")
check("DELETE without token -> 401", status, 401)
status, _ = post("/api/setup", {"agents": []}, token=None)
check("/api/setup without token -> 401", status, 401)

print("== real browser flow on :3000 ==")
errors = []
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(UI, wait_until="networkidle")
    check("dashboard loads", page.get_by_role("banner").count() >= 1, True)

    statuses = page.evaluate(
        """async () => {
          const r = await fetch('/api/agents?workspace=second-brain');
          return {agents: r.status, body: (await r.json()).length};
        }"""
    )
    check("same-origin GET /api/agents stays open", statuses["agents"], 200)

    unauth = page.evaluate(
        """async () => (await fetch('/api/tasks', {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({id: 't-nope', title: 'x', workspace: 'second-brain'})
        })).status"""
    )
    check("browser POST without token -> 401", unauth, 401)

    page.screenshot(path=str(SHOT_DIR / "verify-dashboard-loaded.png"), full_page=True)
    page.keyboard.press("Control+k")
    page.wait_for_timeout(400)
    check("search modal opens on Ctrl+K",
          page.get_by_role("dialog", name=re.compile("search", re.I)).count(), 1)
    page.keyboard.press("Escape")
    browser.close()

print("== console errors ==")
print("\n".join(errors[:8]) if errors else "none")
print("== SUMMARY ==")
passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    if not ok:
        print("FAILED:", name, detail)
print(f"{passed}/{len(results)} checks passed, console errors: {len(errors)}")
