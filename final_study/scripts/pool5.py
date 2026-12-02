"""Exploratory: selection among a pool of FIVE real candidates (the pair + 3 voter systems) using the tests each arm
already generated and ran on all five patches. No new runs. Labels from the official results.json lists.

Pool order (fixed, label-blind): C1, C2, V1, V2, V3. A test is usable if it ran without unstable repeats on C1/C2 and
does not raise the same non-assertion error on every patch. Selectors:
  tests+order : fewest failing admitted tests; ties -> pool order
  tests+vote  : fewest failing admitted tests; ties -> patch whose behaviour signatures agree with most others
  SIM5        : no model; patch whose changed lines are most similar to the other four
  first       : pool order (C1)
Reported on issues where 1-4 of the 5 patches are correct (selection can matter)."""
import collections, difflib, json, pathlib, re, sys
HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from analyze import sig

RUNS = pathlib.Path("/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs")
EXP = pathlib.Path("/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/data/experiments/evaluation/verified")
RES = {d.name: set(json.loads((d / "results" / "results.json").read_text())["resolved"])
       for d in EXP.iterdir() if (d / "results" / "results.json").exists()}
CASEFILES = {"": HERE / "data" / "cases.jsonl", "pair2": HERE / "data" / "cases_pair2.jsonl",
             "pair3": HERE / "data" / "cases_pair3.jsonl", "pair4": HERE / "data" / "cases_pair4.jsonl"}
CASES = {k: {json.loads(l)["instance_id"]: json.loads(l) for l in open(f)} for k, f in CASEFILES.items() if f.exists()}
GROUPS = {"Sonnet 5.5": ["heldout", "ext"], "Qwen3-Coder-30B": ["heldout_qwen", "ext_qwen", "pair2_qwen", "pair3_qwen", "pair4_qwen"],
          "Devstral-Small": ["heldout_devstral-small"], "gpt-oss-120b": ["heldout_gpt-oss-120b"]}
BAD = {"error", "collect_error", "timeout", "crash", "apply_error"}


def changed(p):
    return [re.sub(r"\s+", " ", l[1:].strip()) for l in (p or "").splitlines()
            if l.startswith(("+", "-")) and not l.startswith(("+++", "---")) and l[1:].strip()]


def outcomes(rec):
    """fn -> {patch: first-run result} over C1, C2, V1..V3."""
    out = {}
    for fn, per in (rec.get("final") or {}).items():
        if len({x["status"] for x in per.get("C1", [])}) > 1 or len({x["status"] for x in per.get("C2", [])}) > 1:
            continue  # unstable
        row = {v: per[v][0] for v in ("C1", "C2") if per.get(v)}
        for v, rs in ((rec.get("voters") or {}).get(fn) or {}).items():
            if rs and rs[0].get("status") != "apply_error":
                row[v] = rs[0]
        if len(row) < 5:
            continue
        sts = [r["status"] for r in row.values()]
        if all(s in BAD for s in sts) and len({r.get("exc_type") for r in row.values()}) == 1:
            continue  # broken test
        out[fn] = row
    return out


def select(rec, order, admitted_only, tie):
    outs = outcomes(rec)
    names = set(rec.get("admitted") or []) if admitted_only else set(outs)
    tests = [fn for fn in outs if fn in names]
    fails = {p: sum(outs[fn][p]["status"] != "pass" for fn in tests) for p in order}
    best = min(fails.values())
    cands = [p for p in order if fails[p] == best]
    if len(cands) == 1 or tie == "order":
        return cands[0], fails
    agree = {p: sum(sum(sig(outs[fn][p]) == sig(outs[fn][q]) for q in order if q != p) for fn in outs) for p in cands}
    top = max(agree.values())
    return next(p for p in cands if agree[p] == top), fails


out = {}
for g, splits in GROUPS.items():
    acc = collections.Counter(); n = 0; strata = collections.Counter(); harm = collections.Counter(); ncorrect = 0
    for sp in splits:
        key = sp.split("_")[0] if sp.startswith("pair") else ""
        for f in (RUNS / sp).glob("*/result.json"):
            r = json.loads(f.read_text()); iid = r["instance_id"]; case = CASES[key][iid]
            systems = [c["system"] for c in case["candidates"]] + [v["system"] for v in case["voters"]]
            if len(systems) < 5:
                continue
            order = ["C1", "C2", "V1", "V2", "V3"]
            label = {p: iid in RES[s] for p, s in zip(order, systems)}
            k = sum(label.values())
            if k in (0, 5):
                continue
            n += 1; strata[k] += 1; ncorrect += k
            patches = {p: (case["candidates"][i]["patch"] if i < 2 else case["voters"][i - 2]["patch"]) for i, p in enumerate(order)}
            sims = {p: sum(difflib.SequenceMatcher(None, changed(patches[p]), changed(patches[q]), autojunk=False).ratio()
                           for q in order if q != p) for p in order}
            acc["first (C1)"] += label["C1"]
            acc["SIM5"] += label[max(order, key=lambda p: sims[p])]
            acc["oracle"] += 1
            for a in ["B1", "B2", "P"]:
                rec = r["arms"].get(a, {})
                for mode, adm, tie in [("tests+order", True, "order"), ("tests+vote", True, "vote"), ("norev+vote", False, "vote")]:
                    pick, fails = select(rec, order, adm, tie)
                    acc[f"{a} {mode}"] += label[pick]
                    if mode != "tests+order":
                        harm[f"{a} {mode}"] += sum(label[p] and fails[p] > 0 for p in order)
    out[g] = {"issues": n, "correct_patches_in_pools": ncorrect, "by_n_correct": dict(sorted(strata.items())),
              "correct_picks": dict(acc), "correct_patches_failing_a_test": dict(harm)}
(HERE / "results" / "pool5.json").write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
