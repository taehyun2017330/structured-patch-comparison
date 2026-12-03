"""Run-to-run variation (Qwen, 3 independent runs of held-out) and token-budget sweep (20k/35k/60k)."""
import json, pathlib, sys, itertools
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P
HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from analyze import select_tests
RUNS = _P.RUNS


def picks(split):
    out = {}
    for f in (RUNS / split).glob("*/result.json"):
        r = json.loads(f.read_text())
        if r["n_correct"] == 1:
            out[r["instance_id"]] = {a: r["labels"][select_tests(r["arms"].get(a, {}), True)[0]] for a in ["B1", "B2", "P"]}
    return out


runs = {k: picks(k) for k in ["heldout_qwen", "heldout_qwen_r2", "heldout_qwen_r3"]}
common = set.intersection(*[set(v) for v in runs.values()])
rep = {"n_common": len(common)}
for a in ["B1", "B2", "P"]:
    acc = [sum(runs[k][i][a] for i in common) for k in runs]
    flips = sum(len({runs[k][i][a] for k in runs}) > 1 for i in common)
    rep[a] = {"correct_per_run": acc, "issues_flipping_across_runs": flips}
rep["P_minus_B2_per_run"] = [sum(runs[k][i]["P"] for i in common) - sum(runs[k][i]["B2"] for i in common) for k in runs]
bud = {}
for cap, sp in [(20, "heldout_qwen_cap20k"), (35, "heldout_qwen_cap35k"), (60, "heldout_qwen")]:
    p = picks(sp); ids = sorted(set(p) & common) or sorted(p)
    bud[cap] = {"n": len(ids)} | {a: sum(p[i][a] for i in ids) for a in ["B1", "B2", "P"]}
out = {"repeats": rep, "budget": bud}
(HERE / "results" / "repeats_budget.json").write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
