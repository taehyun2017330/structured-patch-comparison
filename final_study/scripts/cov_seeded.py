"""Coverage-driven arm (COV) and seeded faults.
COV: correct picks on decisive Sonnet issues, next to B1/B2/P on the same issues, plus rejection rates and tokens.
Seeded: share of compiling mutants caught by each arm's admitted tests that pass on the developer fix.
Writes results/cov_seeded.json. With ARM=BND it does the same for the boundary-value arm (results/bnd_seeded.json)."""
import collections, glob, json, os, pathlib, sys
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P
HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from analyze import select_tests, usable_tests

R = str(_P.RUNS)
X = os.environ.get("ARM", "COV"); x = X.lower()
PAIRS = {f"heldout_{x}": "heldout", f"ext_{x}": "ext", f"pair3_{x}": "pair3_sonnet", f"pair4_{x}": "pair4_sonnet"}
BOUNDARY = {"<=", ">=", "(?<![<>=!])<(?![<=])", "(?<![<>=!-])>(?![>=])"}
ARMS = ["B1", "B2", "P"]
out = {"cov": {}, "seeded": {}}


def sign_p(w, l):
    from math import comb
    n = w + l
    if n == 0:
        return 1.0
    k = min(w, l)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2 ** n)


tot = collections.Counter(); disc = collections.Counter(); rej = collections.Counter(); tok = []
for cs, base in PAIRS.items():
    acc = collections.Counter(); n = 0; w = collections.Counter()
    for f in glob.glob(f"{R}/{cs}/*/result.json"):
        r = json.load(open(f)); iid = r["instance_id"]
        bf = pathlib.Path(f"{R}/{base}/{iid}/result.json")
        cov = r["arms"].get(X, {})
        tok.append((cov.get("acct") or {}).get("tokens", 0))
        fin = cov.get("final") or {}
        tests = usable_tests(fin, cov.get("admitted") or [])
        for c in ("C1", "C2"):
            key = "correct" if r["labels"][c] else "wrong"
            rej[key + "_total"] += 1
            rej[key + "_rejected"] += any(fin[fn][c][0]["status"] != "pass" for fn in tests)
        if r["n_correct"] != 1 or not bf.exists():
            continue
        b = json.load(open(bf)); n += 1
        ok = {X: r["labels"][select_tests(cov, True)[0]], "B0": r["labels"]["C1"]}
        for a in ARMS:
            ok[a] = b["labels"][select_tests(b["arms"].get(a, {}), True)[0]]
        for a, v in ok.items():
            acc[a] += v
        for a in ARMS:
            if ok[X] != ok[a]:
                w[f"{X}_vs_{a}_" + ("win" if ok[X] else "loss")] += 1
    out["cov"][base] = {"decisive": n, "correct": dict(acc), "disagreements": dict(w)}
    tot["decisive"] += n
    for a, v in acc.items():
        tot[a] += v
    for k, v in w.items():
        disc[k] += v
out["cov"]["all"] = {"decisive": tot["decisive"], "correct": {a: tot[a] for a in ["B0", "B1", "B2", "P", X]},
                     "disagreements": dict(disc),
                     "sign_p": {a: sign_p(disc[f"{X}_vs_{a}_win"], disc[f"{X}_vs_{a}_loss"]) for a in ARMS},
                     "wrong_rejected_pct": round(100 * rej["wrong_rejected"] / max(1, rej["wrong_total"]), 1),
                     "correct_rejected_pct": round(100 * rej["correct_rejected"] / max(1, rej["correct_total"]), 1),
                     "median_tokens": sorted(tok)[len(tok) // 2] if tok else None, "issues": len(tok)}

# seeded: merge the base arms with COV for the same issue
seed = collections.defaultdict(dict)
for f in glob.glob(f"{R}/seeded/*/*/seeded.json"):
    sp = pathlib.Path(f).parent.parent.name
    if sp not in PAIRS and sp.rsplit("_", 1)[-1] in ("cov", "bnd", "pall"):
        continue  # another extra method's seeded runs; counting them would double the base mutants
    if sp == "pilot":
        continue  # the pilot only checked the pipeline; the report gives no results from it
    d = json.load(open(f))
    seed[(PAIRS.get(sp, sp), d["instance_id"])][sp] = d
caught = collections.Counter(); total = 0; issues = 0; by_op = collections.defaultdict(collections.Counter)
for (sp, iid), ds in seed.items():
    base = ds.get(sp)
    if not base or not base["mutants"]:
        continue
    covd = next((v for k, v in ds.items() if k != sp), None)
    issues += 1
    for i, m in enumerate(base["mutants"]):
        if not m["compiles"]:
            continue
        total += 1; by_op[m["op"]]["n"] += 1
        arms = dict(m["caught"])
        if covd and i < len(covd["mutants"]) and covd["mutants"][i]["compiles"]:
            arms.update(covd["mutants"][i]["caught"])
        for a in ARMS + [X]:
            c = bool(arms.get(a))
            caught[a] += c; by_op[m["op"]][a] += c
        caught["any"] += any(bool(v) for v in arms.values())
out["seeded"] = {"issues": issues, "mutants": total,
                 "caught_pct": {a: round(100 * caught[a] / max(1, total), 1) for a in ARMS + [X, "any"]},
                 "by_op": {op: dict(v) for op, v in by_op.items()},
                 "cov_issues_with_seeded": sum(1 for ds in seed.values() if len(ds) > 1)}
# Fair comparison with COV: only issues where COV was run (held-out and the two new pairs)
c = collections.Counter(); n = 0; iss = 0; ops = collections.defaultdict(collections.Counter)
for cs, base in PAIRS.items():
    for f in glob.glob(f"{R}/seeded/{cs}/*/seeded.json"):
        cv = json.load(open(f)); bf = f.replace(f"/{cs}/", f"/{base}/")
        if not pathlib.Path(bf).exists():
            continue
        b = json.load(open(bf))
        if not b["mutants"]:
            continue
        iss += 1
        for i, m in enumerate(b["mutants"]):
            if not m["compiles"]:
                continue
            n += 1; arms = dict(m["caught"])
            if i < len(cv["mutants"]) and cv["mutants"][i]["compiles"]:
                arms.update(cv["mutants"][i]["caught"])
            kind = "boundary" if m["op"] in BOUNDARY else m["op"]
            ops[kind]["n"] += 1
            for a in ARMS + [X]:
                c[a] += bool(arms.get(a)); ops[kind][a] += bool(arms.get(a))
            c["any"] += any(map(bool, arms.values()))
out["seeded_common"] = {"issues": iss, "mutants": n, "caught": dict(c),
                        "caught_pct": {k: round(100 * v / max(1, n), 1) for k, v in c.items()},
                        "by_op": {k: dict(v) for k, v in ops.items()}}
(HERE / "results" / f"{x}_seeded.json").write_text(json.dumps(out, indent=1))
print(json.dumps({"cov_all": out["cov"]["all"], "seeded": {k: v for k, v in out["seeded"].items() if k != "by_op"}}, indent=1))
