import os, sys, tempfile, threading, collections

tmp = tempfile.mkdtemp(prefix="evprobe-")
os.environ["SECOND_BRAIN_VAULT"] = tmp
sys.path.insert(0, r"D:\projects\second-brain")
from brain import events  # noqa: E402

THREADS, PER = 20, 10
seqs, err = [], []
guard = threading.Lock()


def worker():
    try:
        for _ in range(PER):
            rec = events.emit("PROBE", workspace="probe")
            with guard:
                seqs.append(rec["sequence"])
    except Exception as exc:  # noqa: BLE001
        with guard:
            err.append(repr(exc))


ts = [threading.Thread(target=worker) for _ in range(THREADS)]
for t in ts:
    t.start()
for t in ts:
    t.join()

emitted = THREADS * PER
dupes = {s: c for s, c in collections.Counter(seqs).items() if c > 1}
recs = events.read_events(workspace="probe", limit=0)
edir = events.events_dir("probe")
raw = sum(1 for p in edir.glob("*.jsonl") for l in p.read_text(encoding="utf-8").splitlines() if l.strip())

print("vault:", tmp)
print("emitted:", emitted, "unique seq:", len(set(seqs)), "duplicated seqs:", len(dupes))
print("gaps in 1..max:", sorted(set(range(1, max(seqs) + 1)) - set(seqs))[:10], "of max", max(seqs))
print("non-json lines:", raw - len(recs), "readable records:", len(recs))
print("errors:", err[:3])
