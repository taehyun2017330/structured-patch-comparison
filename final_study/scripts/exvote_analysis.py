"""Model-free baseline from existing tests (see exvote_issue.py). Two selectors on decisive issues:
  EXTEST : pick the candidate that fails fewer existing tests (ties -> C1)
  EXVOTE : for each test, take the outcome most voter patches share (at least 2 of 3) and pick the candidate that
           matches it on more tests (ties -> C1)
Also reports how often existing tests separate the candidates at all."""
import json, pathlib
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P
HERE = pathlib.Path(__file__).resolve().parents[1]
R = (_P.RUNS / "exvote")
heldout = {l.strip() for l in open(HERE / "data" / "heldout_ids.txt") if l.strip()}
rows = []
for f in sorted(R.glob("*/exvote.json")):
    d = json.loads(f.read_text())
    res = d["results"]
    tests = sorted(set(res.get("C1", {})) & set(res.get("C2", {})))
    fails = {c: sum(res[c][t] == "fail" for t in tests) for c in ("C1", "C2")}
    extest = "C2" if fails["C2"] < fails["C1"] else "C1"
    agree = {"C1": 0, "C2": 0}; used = 0
    for t in tests:
        vs = [res[v][t] for v in ("V1", "V2", "V3") if t in res.get(v, {})]
        if len(vs) < 2:
            continue
        maj = max(set(vs), key=vs.count)
        if vs.count(maj) < 2:
            continue
        used += 1
        for c in ("C1", "C2"):
            agree[c] += res[c][t] == maj
    exvote = "C2" if agree["C2"] > agree["C1"] else "C1"
    separates = any(res["C1"][t] != res["C2"][t] for t in tests)
    rows.append({"instance_id": d["instance_id"], "held_out": d["instance_id"] in heldout, "tests": len(tests),
                 "separates": separates, "EXTEST": d["labels"][extest], "EXVOTE": d["labels"][exvote],
                 "B0": d["labels"]["C1"]})
out = {}
for name, sub in [("all", rows), ("held_out", [r for r in rows if r["held_out"]])]:
    out[name] = {"issues": len(sub), "with_tests": sum(r["tests"] > 0 for r in sub),
                 "existing_tests_separate": sum(r["separates"] for r in sub),
                 "B0": sum(r["B0"] for r in sub), "EXTEST": sum(r["EXTEST"] for r in sub), "EXVOTE": sum(r["EXVOTE"] for r in sub)}
(HERE / "results" / "exvote.json").write_text(json.dumps({"summary": out, "rows": rows}, indent=1))
print(json.dumps(out, indent=1))
