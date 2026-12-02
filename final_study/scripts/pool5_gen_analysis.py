"""Five-candidate generation (SEL_POOL5=1): the generator saw all five anonymous diffs, and the tests ran on all five.
Selection: candidate with the fewest failing admitted usable tests, ties go to pool order (C1..C5).
Compared with the same model's pair-mode tests reused on five patches (scripts/pool5.py logic) on the same issues.
Labels from the official results.json lists."""
import json, pathlib, sys
HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
RUNS = pathlib.Path("/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs")
EXP = pathlib.Path("/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/data/experiments/evaluation/verified")
CASES = {json.loads(l)["instance_id"]: json.loads(l) for l in open(HERE / "data" / "cases.jsonl")}
RES = {}
BAD = {"error", "collect_error", "timeout", "crash", "apply_error"}


def resolved(system):
    if system not in RES:
        RES[system] = set(json.loads((EXP / system / "results" / "results.json").read_text())["resolved"])
    return RES[system]


def pick(rec, order, admitted_only=True):
    final = rec.get("final") or {}
    names = set(rec.get("admitted") or []) if admitted_only else set(final)
    tests = []
    for fn, per in final.items():
        if fn not in names or any(len({x["status"] for x in per.get(p, [])}) > 1 for p in order):
            continue
        if any(not per.get(p) for p in order):
            continue
        sts = [per[p][0] for p in order]
        if all(s["status"] in BAD for s in sts) and len({s.get("exc_type") for s in sts}) == 1:
            continue
        tests.append(fn)
    fails = {p: sum(final[fn][p][0]["status"] != "pass" for fn in tests) for p in order}
    best = min(fails.values())
    return next(p for p in order if fails[p] == best), fails, len(tests)


out = {}
for model, pair_split in [("gpt-oss-120b", "heldout_gpt-oss-120b"), ("qwen3-coder-30b", "heldout_qwen")]:
    acc = {"issues": 0, "first": 0, "oracle": 0}
    harm = {}
    for f in sorted((RUNS / f"pool5_{model}").glob("*/result.json")):
        r = json.loads(f.read_text()); iid = r["instance_id"]; case = CASES[iid]
        systems = [c["system"] for c in case["candidates"]] + [v["system"] for v in case["voters"]]
        order = [f"C{k}" for k in range(1, len(systems) + 1)]
        label = {p: iid in resolved(s) for p, s in zip(order, systems)}
        k = sum(label.values())
        if k in (0, len(order)):
            continue
        acc["issues"] += 1; acc["first"] += label["C1"]; acc["oracle"] += 1
        for a in ["B2", "P"]:
            for mode, adm in [("", True), ("-norev", False)]:
                p, fails, n = pick(r["arms"].get(a, {}), order, adm)
                acc[f"{a}5{mode}"] = acc.get(f"{a}5{mode}", 0) + label[p]
                harm[f"{a}5{mode}"] = harm.get(f"{a}5{mode}", 0) + sum(label[q] and fails[q] > 0 for q in order)
    out[model] = {"correct_picks": acc, "correct_patches_failing_a_test": harm}
(HERE / "results" / "pool5_gen.json").write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
