import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

VAULT = Path(r"D:\projects\second-brain")
TOKEN = (VAULT / ".trust" / "http-token").read_text(encoding="utf-8").strip()
API = os.environ.get("BRAIN_TEST_API", "http://127.0.0.1:8000")
results = []


def check(name, got, want):
    ok = got == want
    results.append((name, ok, f"got={got} want={want}"))
    print(("PASS " if ok else "FAIL ") + f"{name} -> {got} (want {want})")


def post(path, body, token=None, origin=None, method="POST"):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(), method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if origin:
        req.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return f"ERR {exc!r}", {}, ""


task = {"id": "t-authmatrix-1", "title": "auth matrix probe", "workspace": "second-brain",
        "project": "second-brain", "agent": "qoder", "status": "backlog"}

print("API under test:", API)
check("no token -> 401", post("/api/tasks", task)[0], 401)
check("bad token -> 401", post("/api/tasks", task, token="wrong")[0], 401)
check("foreign Origin -> 403", post("/api/tasks", task, TOKEN,
                                    "https://evil.example")[0], 403)
check("same-origin + token -> 200", post("/api/tasks", task, TOKEN,
                                         "http://localhost:3000")[0], 200)
check("no Origin + token -> 200", post("/api/tasks", {**task, "id": "t-authmatrix-2",
                                                      "title": "cli probe"}, TOKEN)[0], 200)
check("setup without token -> 401", post("/api/setup", {"agents": []})[0], 401)
check("DELETE without token -> 401", post("/api/tasks/t-authmatrix-1", {},
                                          method="DELETE")[0], 401)
check("GET /api/agents open", post("/api/agents", None) if False else
      urllib.request.urlopen(API + "/api/agents?workspace=second-brain", timeout=25).status, 200)

print("== 503 under lock contention ==")
holder = subprocess.Popen([sys.executable, "-c",
                           "import sys; sys.path.insert(0, r'D:\\projects\\second-brain');"
                           "from brain.paths import lock;"
                           "f=lock(timeout=60.0); f.__enter__();"
                           "import time; time.sleep(45)"],
                          cwd=str(VAULT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(3)
status, headers, body = post("/api/tasks", {**task, "id": "t-authmatrix-3",
                                           "title": "busy probe"}, TOKEN)
check("mutation while locked -> 503", status, 503)
print("   Retry-After:", headers.get("Retry-After"), "| body:", body[:90].replace("\n", " "))
holder.kill()

print("== SUMMARY ==")
passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    if not ok:
        print("FAILED:", name, detail)
print(f"{passed}/{len(results)} checks passed")
