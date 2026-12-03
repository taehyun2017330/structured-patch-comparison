"""Run a split with N parallel issue workers; writes results/progress.json after each issue."""
import concurrent.futures as cf, json, pathlib, subprocess, sys, time
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[0])); import paths as _P
HERE = pathlib.Path(__file__).resolve().parent
RUNS = _P.RUNS
split, workers = sys.argv[1], int(sys.argv[2])  # split = output dir name under runs/
if len(sys.argv) > 3:  # explicit id list (e.g. data/ext_ids.txt)
    ids = [l.strip() for l in open(sys.argv[3]) if l.strip()]
else:
    ids = [json.loads(l)["instance_id"] for l in open(HERE / "data" / "cases.jsonl") if json.loads(l).get("split") == split]


SPLITS = [("pilot", 24, "Pilot · Sonnet"), ("heldout", 60, "Held-out · Sonnet"), ("heldout_qwen", 60, "Held-out · Qwen"),
          ("ext", 58, "Extension · Sonnet"), ("ext_qwen", 58, "Extension · Qwen"), ("pilot_qwen", 24, "Pilot · Qwen"),
          ("pair2_qwen", 80, "Pair 2 · Qwen"), ("heldout_gpt-oss-120b", 60, "Held-out · gpt-oss-120b"),
          ("heldout_devstral-small", 60, "Held-out · Devstral")]


def progress():
    sp = []
    for s, tot, nm in SPLITS:
        sp.append({"name": nm, "done": len(list((RUNS / s).glob("*/result.json"))), "total": tot})
    calls = toks = 0
    for f in RUNS.glob("*/*/llm_calls.jsonl"):
        for l in open(f):
            d = json.loads(l); calls += 1; toks += d.get("tokens", 0)
    (HERE / "results" / "progress.json").write_text(json.dumps({"splits": sp, "calls": calls, "tokens": toks, "model": "Claude Sonnet 5.5", "time": time.strftime("%H:%M")}))


def one(iid):
    out = RUNS / split / iid
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "stdout.log", "a") as f:
        p = subprocess.run([sys.executable, str(HERE / "run_issue.py"), iid, str(out)], stdout=f, stderr=subprocess.STDOUT, timeout=5400)
    progress()
    print(time.strftime("%H:%M:%S"), iid, "rc", p.returncode, flush=True)
    return p.returncode


progress()
for attempt in range(2):  # second pass retries issues without a result (infra failures)
    todo = [i for i in ids if not (RUNS / split / i / "result.json").exists()]
    if not todo:
        break
    with cf.ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, todo))
print("BATCH DONE", split)
