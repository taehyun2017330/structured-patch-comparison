"""Run a split with N parallel issue workers; writes results/progress.json after each issue."""
import concurrent.futures as cf, json, pathlib, subprocess, sys, time
HERE = pathlib.Path(__file__).resolve().parent
RUNS = pathlib.Path("/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs")
split, workers = sys.argv[1], int(sys.argv[2])
ids = [json.loads(l)["instance_id"] for l in open(HERE / "data" / "cases.jsonl") if json.loads(l).get("split") == split]


def progress():
    sp = []
    for s, tot in (("pilot", 24), ("heldout", 60)):
        sp.append({"name": {"pilot": "Pilot", "heldout": "Held-out"}[s], "done": len(list((RUNS / s).glob("*/result.json"))), "total": tot})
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
