import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

VAULT = r"D:\projects\second-brain"
API = os.environ.get("BRAIN_TEST_API", "http://127.0.0.1:8123")
TOKEN = open(os.path.join(VAULT, ".trust", "http-token"), encoding="utf-8").read().strip()

holder = subprocess.Popen(
    [sys.executable, "-c",
     "import sys; sys.path.insert(0, r'D:\\projects\\second-brain');"
     "from brain.paths import lock;"
     "f = lock(timeout=5.0);"
     "h = f.__enter__();"
     "print('HELD', flush=True);"
     "import time; time.sleep(40)"],
    cwd=VAULT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

first = holder.stdout.readline().strip()
print("holder says:", first)
time.sleep(1)

cli = subprocess.run([sys.executable, os.path.join(VAULT, "engine.py"), "tasks",
                      "-w", "second-brain"], capture_output=True, text=True, timeout=120,
                     cwd=VAULT)
print(f"CLI under contention: exit={cli.returncode} "
      f"stderr={cli.stderr.strip()[:90]!r} stdout_start={cli.stdout.strip()[:24]!r}")


def post(path, body, method="POST"):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(), method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {TOKEN}")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return f"ERR {exc!r}", {}, ""


task = {"id": "t-lockprobe-1", "title": "lock contention probe", "workspace": "second-brain",
        "project": "second-brain", "agent": "qoder", "status": "backlog"}
status, headers, body = post("/api/tasks", task)
print(f"POST /api/tasks under held lock -> {status} Retry-After={headers.get('Retry-After')}")
print("   body:", body[:160].replace("\n", " "))

created = None
try:
    created = json.loads(body).get("id") or json.loads(body).get("task_id")
except Exception:  # noqa: BLE001
    pass
if status == 200 and created:
    status2, _, b2 = post(f"/api/tasks/{created}/move", {"status": "planning"})
    print(f"   move probe -> {status2}: {b2[:110].replace(chr(10), ' ')}")

holder.kill()
