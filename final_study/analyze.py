"""Compute selections and metrics from recorded runs. Rules are fixed in PREREGISTRATION.md.

Per LLM arm A (B1, B2, P), using the frozen final module:
  * test set = reviewer-ADMITTED tests (ablation "-norev": all generated tests)
  * drop a test if its two repeats disagree on either candidate (unstable)
  * drop a test if both candidates raise the same non-assertion error (test is broken)
  * candidate failures = #remaining tests whose status != pass
  * select the candidate with fewer failures; ties (incl. no tests) -> fixed order C1 (= B0)
VOTE-A (expectation-free): run A's generated inputs on the 3 other systems' patches;
  per test, majority behavior signature among voters (>=2/3 agree); select the candidate
  agreeing with more majorities; ties -> C1. Uses no expected values and no reviewer.
B0: C1. SIM: patch-consensus (computed in scripts/a1_static_baselines.py, re-derived here).
"""
import json, math, pathlib, sys, collections
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[0])); import paths as _P

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "scripts"))
RUNS = _P.RUNS
ARMS = ["B1", "B2", "P"]
SPLITS = ["pilot", "heldout", "ext", "pilot_qwen", "heldout_qwen", "ext_qwen", "pair2_qwen", "pair3_qwen", "pair4_qwen",
          "heldout_gpt-oss-120b", "heldout_devstral-small", "heldout_qwen_r2", "heldout_qwen_r3",
          "heldout_qwen_cap20k", "heldout_qwen_cap35k", "heldout_r2", "heldout_r3", "pair3_sonnet", "pair4_sonnet"]
BAD = {"error", "collect_error", "timeout", "crash", "apply_error"}


def sig(r):
    return (r.get("status"), r.get("exc_type"), (r.get("msg") or "")[:120])


def usable_tests(final, names):
    keep = []
    for fn in names:
        per = final.get(fn)
        if not per or "C1" not in per or "C2" not in per:
            continue
        ok = True
        for v in ("C1", "C2"):
            st = [x["status"] for x in per[v]]
            if len(set(st)) > 1:
                ok = False
        a, b = per["C1"][0], per["C2"][0]
        if a["status"] in BAD and b["status"] in BAD and a.get("exc_type") == b.get("exc_type"):
            ok = False
        if ok:
            keep.append(fn)
    return keep


def select_tests(rec, admitted_only=True):
    final = rec.get("final") or {}
    names = (rec.get("admitted") or []) if admitted_only else list(final)
    tests = usable_tests(final, names)
    f = {v: sum(final[fn][v][0]["status"] != "pass" for fn in tests) for v in ("C1", "C2")}
    disc = sum((final[fn]["C1"][0]["status"] == "pass") != (final[fn]["C2"][0]["status"] == "pass") for fn in tests)
    if f["C1"] == f["C2"]:
        return "C1", {"tests": len(tests), "disc": disc, "fallback": True, "fails": f}
    return min(f, key=f.get), {"tests": len(tests), "disc": disc, "fallback": False, "fails": f}


def select_vote(rec):
    final, vot = rec.get("final") or {}, rec.get("voters") or {}
    tests = usable_tests(final, list(final))
    agree = {"C1": 0, "C2": 0}
    used = 0
    for fn in tests:
        sigs = [sig(rs[0]) for v, rs in (vot.get(fn) or {}).items() if rs and rs[0].get("status") != "apply_error"]
        if len(sigs) < 2:
            continue
        (maj, cnt), = collections.Counter(sigs).most_common(1)
        if cnt < 2:
            continue
        used += 1
        for v in ("C1", "C2"):
            agree[v] += sig(final[fn][v][0]) == maj
    if agree["C1"] == agree["C2"]:
        return "C1", {"tests": used, "fallback": True}
    return max(agree, key=agree.get), {"tests": used, "fallback": False}


def _changed(p):
    import re
    return ["%s%s" % (l[0], re.sub(r"\s+", " ", l[1:].strip())) for l in p.splitlines()
            if l.startswith(("+", "-")) and not l.startswith(("+++", "---")) and l[1:].strip()]


def sel_sim(case):
    """Same rule as scripts/a1_static_baselines.py."""
    import difflib
    c1, c2 = case["candidates"]
    vs = [v["patch"] for v in case["voters"]]
    if not vs:
        return "C1"
    s = lambda a, b: difflib.SequenceMatcher(None, _changed(a), _changed(b), autojunk=False).ratio()
    s1 = sum(s(c1["patch"], v) for v in vs) / len(vs)
    s2 = sum(s(c2["patch"], v) for v in vs) / len(vs)
    return "C2" if s2 > s1 + 1e-9 else "C1"


def sign_test(w, l):
    n = w + l
    if n == 0:
        return 1.0
    k = min(w, l)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def tok_by(recs, split):
    t = collections.defaultdict(list)
    for r in recs:
        if r["split"] == split:
            for a in ARMS:
                t[a].append(((r["arms"].get(a) or {}).get("acct") or {}).get("tokens", 0))
    return t


def utility(rows, recs, tok):
    util = {}
    for a in ARMS:
        xs = [x["info"][a] for x in rows]
        harm = repro = n_adm = n_gen = 0
        for r in recs:
            rec = r["arms"].get(a, {})
            final = rec.get("final") or {}
            adm = usable_tests(final, rec.get("admitted") or [])
            n_adm += len(rec.get("admitted") or [])
            n_gen += len(final)
            harm += any(r["labels"][v] and any(final[fn][v][0]["status"] != "pass" for fn in adm) for v in ("C1", "C2"))
            repro += any(final[fn].get("orig", [{}])[0].get("status") not in ("pass", None) for fn in adm)
        # validity vs the developer patch (evaluation only): admitted tests that pass on the reference fix
        g_adm = g_adm_pass = g_all = g_all_pass = 0
        for r in recs:
            rec = r["arms"].get(a, {})
            gold = rec.get("gold") or {}
            for fn, per in gold.items():
                st = (per.get("gold") or [{}])[0].get("status")
                if st in (None, "apply_error"):
                    continue
                g_all += 1; g_all_pass += st == "pass"
                if fn in (rec.get("admitted") or []):
                    g_adm += 1; g_adm_pass += st == "pass"
        util_valid = {"gold_checked_admitted": g_adm, "gold_valid_admitted": g_adm_pass,
                      "gold_checked_all": g_all, "gold_valid_all": g_all_pass}
        util[a] = {"issues": len(xs), "with_admitted_usable_tests": sum(i["tests"] > 0 for i in xs),
                   "with_discriminating_test": sum(i["disc"] > 0 for i in xs), "fallback": sum(i["fallback"] for i in xs),
                   "mean_tokens": round(sum(tok[a]) / max(1, len(tok[a]))), "harmful_rejection_issues": harm,
                   "bug_reproduced_issues": repro, "tests_generated": n_gen, "tests_admitted": n_adm, **util_valid}
    return util


def main():
    cases = {json.loads(l)["instance_id"]: json.loads(l) for l in open(HERE / "data" / "cases.jsonl")}
    pcases = {}
    for n in (2, 3, 4):
        f = HERE / "data" / f"cases_pair{n}.jsonl"
        if f.exists():
            pcases[f"pair{n}"] = {json.loads(l)["instance_id"]: json.loads(l) for l in open(f)}
    recs = []
    for split in SPLITS:
        for f in sorted((RUNS / split).glob("*/result.json")):
            r = json.loads(f.read_text())
            r["split"] = split
            recs.append(r)
    methods = ["B0", "SIM"] + [f"VOTE-{a}" for a in ARMS] + ARMS + [f"{a}-norev" for a in ARMS]
    rows = []
    tok = collections.defaultdict(list)
    for r in recs:
        c = (pcases[r["split"][:5]] if r["split"].startswith("pair") else cases)[r["instance_id"]]
        picks = {"B0": "C1", "SIM": sel_sim(c)}
        info = {}
        for a in ARMS:
            rec = r["arms"].get(a, {})
            picks[a], info[a] = select_tests(rec, True)
            picks[f"{a}-norev"], _ = select_tests(rec, False)
            picks[f"VOTE-{a}"], info[f"VOTE-{a}"] = select_vote(rec)
            tok[a].append((rec.get("acct") or {}).get("tokens", 0))
        rows.append({"instance_id": r["instance_id"], "repo": r["repo"], "split": r["split"],
                     "n_correct": r["n_correct"], "labels": r["labels"], "picks": picks, "info": info,
                     "correct": {m: bool(r["labels"][picks[m]]) for m in methods}})
    out = {"n_runs": len(recs), "methods": methods, "by": {}}
    for split in SPLITS:
        for strat in ("1", "all"):
            sub = [x for x in rows if x["split"] == split and (strat == "all" or str(x["n_correct"]) == strat)]
            out["by"][f"{split}/{strat}"] = {m: {"k": sum(x["correct"][m] for x in sub), "n": len(sub)} for m in methods}
    # paired comparisons on the decisive stratum (n_correct==1), per split
    pairs = {}
    for split in SPLITS:
        sub = [x for x in rows if x["split"] == split and x["n_correct"] == 1]
        for a, b in [("P", "B2"), ("P", "B1"), ("B2", "B1"), ("P", "B0"), ("B2", "B0"), ("P", "SIM"),
                     ("P", "VOTE-P"), ("B2", "VOTE-B2")]:
            w = sum(x["correct"][a] and not x["correct"][b] for x in sub)
            l = sum(x["correct"][b] and not x["correct"][a] for x in sub)
            pairs[f"{split}:{a}_vs_{b}"] = {"wins": w, "losses": l, "p_sign": round(sign_test(w, l), 4)}
    out["paired"] = pairs
    # test utility & disagreement among arms
    out["utility_by_split"] = {sp: utility([x for x in rows if x["split"] == sp], [r for r in recs if r["split"] == sp], tok_by(recs, sp))
                               for sp in SPLITS}
    util = {}
    for a in ARMS:
        xs = [x["info"][a] for x in rows]
        harm = repro = n_adm = n_gen = n_withheld = 0
        for r in recs:
            rec = r["arms"].get(a, {})
            final = rec.get("final") or {}
            adm = usable_tests(final, rec.get("admitted") or [])
            n_adm += len(rec.get("admitted") or [])
            n_gen += len(final)
            # harmful rejection: a candidate that passes hidden tests fails >=1 admitted usable test
            harm += any(r["labels"][v] and any(final[fn][v][0]["status"] != "pass" for fn in adm) for v in ("C1", "C2"))
            # bug reproduction: >=1 admitted usable test fails on original code
            repro += any(final[fn].get("orig", [{}])[0].get("status") not in ("pass", None) for fn in adm)
        # validity vs the developer patch (evaluation only): admitted tests that pass on the reference fix
        g_adm = g_adm_pass = g_all = g_all_pass = 0
        for r in recs:
            rec = r["arms"].get(a, {})
            gold = rec.get("gold") or {}
            for fn, per in gold.items():
                st = (per.get("gold") or [{}])[0].get("status")
                if st in (None, "apply_error"):
                    continue
                g_all += 1; g_all_pass += st == "pass"
                if fn in (rec.get("admitted") or []):
                    g_adm += 1; g_adm_pass += st == "pass"
        util_valid = {"gold_checked_admitted": g_adm, "gold_valid_admitted": g_adm_pass,
                      "gold_checked_all": g_all, "gold_valid_all": g_all_pass}
        util[a] = {"issues": len(xs), "with_admitted_usable_tests": sum(i["tests"] > 0 for i in xs),
                   "with_discriminating_test": sum(i["disc"] > 0 for i in xs),
                   "fallback": sum(i["fallback"] for i in xs),
                   "mean_tokens": round(sum(tok[a]) / max(1, len(tok[a]))),
                   "harmful_rejection_issues": harm, "bug_reproduced_issues": repro,
                   "tests_generated": n_gen, "tests_admitted": n_adm, **util_valid}
    out["utility"] = util
    out["arm_disagreement"] = sum(len({x["picks"][a] for a in ARMS}) > 1 for x in rows)
    out["rows"] = rows
    (HERE / "results" / "selection_results.json").write_text(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    o = main()
    print(json.dumps({k: v for k, v in o.items() if k != "rows"}, indent=1))
