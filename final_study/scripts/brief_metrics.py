"""Metrics the project brief, proposal and midterm plan asked for, from the recorded runs (no new runs):
  (a) wrong patches rejected and correct patches rejected, per arm, and wrong patches caught per admitted test
  (b) held-out repositories: held-out issues from repositories that never appear in the pilot
  (c) eligibility as in the proposal: pairs where both candidates pass the existing tests we ran (EXTEST runs)
  (d) stability: run-to-run disagreement on repeated tests, execution errors, ties and fallbacks
A patch is "rejected" by an arm when it fails at least one of the arm's admitted, usable tests."""
import json, glob, pathlib, sys, collections
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P
HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from analyze import usable_tests, select_tests

R = str(_P.RUNS)
SON = ["heldout", "ext", "pair3_sonnet", "pair4_sonnet"]
ARMS = ["B1", "B2", "P"]


def load(sps):
    for sp in sps:
        for f in glob.glob(f"{R}/{sp}/*/result.json"):
            r = json.load(open(f)); r["_split"] = sp
            yield r


out = {}
# (a) rejection of wrong and correct candidates (all strata), tests per arm
rej = {a: collections.Counter() for a in ARMS}
for r in load(SON):
    for a in ARMS:
        rec = r["arms"].get(a, {}); fin = rec.get("final") or {}
        tests = usable_tests(fin, rec.get("admitted") or [])
        rej[a]["admitted_tests"] += len(tests)
        for c in ("C1", "C2"):
            failed = any(fin[fn][c][0]["status"] != "pass" for fn in tests)
            key = "correct" if r["labels"][c] else "wrong"
            rej[a][f"{key}_total"] += 1; rej[a][f"{key}_rejected"] += failed
out["rejection_sonnet"] = {a: {**dict(v), "wrong_rejected_pct": round(100 * v["wrong_rejected"] / v["wrong_total"], 1),
                               "correct_rejected_pct": round(100 * v["correct_rejected"] / v["correct_total"], 1),
                               "wrong_caught_per_test": round(v["wrong_rejected"] / max(1, v["admitted_tests"]), 3)}
                           for a, v in rej.items()}

# (b) held-out repositories (repos absent from the pilot), decisive issues, Sonnet held-out + extension
pilot_repos = {json.load(open(f))["repo"] for f in glob.glob(f"{R}/pilot/*/result.json")}
acc = collections.Counter(); n = 0; repos = set()
for r in load(["heldout", "ext"]):
    if r["n_correct"] != 1 or r["repo"] in pilot_repos:
        continue
    n += 1; repos.add(r["repo"])
    acc["B0"] += r["labels"]["C1"]
    for a in ARMS:
        acc[a] += r["labels"][select_tests(r["arms"].get(a, {}), True)[0]]
out["unseen_repos"] = {"pilot_repos": sorted(pilot_repos), "repos": sorted(repos), "issues": n, "correct": dict(acc)}

# (c) proposal eligibility: both candidates pass every existing test we ran that passes on ... (EXTEST data, decisive)
ex = {}
for f in glob.glob(f"{R}/exvote/*/exvote.json"):
    d = json.load(open(f)); res = d["results"]
    tests = set(res.get("C1", {})) & set(res.get("C2", {}))
    ex[d["instance_id"]] = bool(tests) and all(res["C1"][t] != "fail" and res["C2"][t] != "fail" for t in tests)
acc = collections.Counter(); n = 0; n_in = 0
for r in load(["heldout", "ext"]):
    if r["n_correct"] != 1 or r["instance_id"] not in ex:
        continue
    n_in += 1
    if not ex[r["instance_id"]]:
        continue
    n += 1; acc["B0"] += r["labels"]["C1"]
    for a in ARMS:
        acc[a] += r["labels"][select_tests(r["arms"].get(a, {}), True)[0]]
out["eligible_both_pass_existing"] = {"issues_checked": n_in, "eligible": n, "correct": dict(acc)}

# (d) stability on the Sonnet held-out runs: repeat disagreement, errors, ties/fallbacks
st = {a: collections.Counter() for a in ARMS}
for r in load(["heldout", "ext"]):
    for a in ARMS:
        rec = r["arms"].get(a, {}); fin = rec.get("final") or {}
        for fn, per in fin.items():
            for c in ("C1", "C2"):
                runs = [x["status"] for x in per.get(c, [])]
                if len(runs) == 2:
                    st[a]["test_runs_repeated"] += 1; st[a]["repeat_disagree"] += runs[0] != runs[1]
                    st[a]["execution_errors"] += sum(s in ("error", "collect_error", "timeout", "crash") for s in runs)
        _, info = select_tests(rec, True)
        st[a]["issues"] += 1; st[a]["fallbacks"] += info["fallback"]
        st[a]["no_usable_tests"] += info["tests"] == 0
        st[a]["withheld"] += len(fin) - len(rec.get("admitted") or [])
out["stability_sonnet"] = {a: dict(v) for a, v in st.items()}
(HERE / "results" / "brief_metrics.json").write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
