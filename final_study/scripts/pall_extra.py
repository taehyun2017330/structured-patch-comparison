"""PALL ablation (P without its skip rule), measures from data/pall_plan.md, on the 316 decisive Sonnet test issues.
Compares PALL with P and B2 from the base runs of the same issues. Writes results/pall.json."""
import json, os, sys, pathlib, statistics, collections
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import paths as _P
from analyze import select_tests, usable_tests
import math


def wilson(k, n, z=1.96):
    p = k / n; d = 1 + z * z / n; c = p + z * z / (2 * n); r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - r) / d, (c + r) / d

def newcombe(a, b, c, d):  # paired proportions, Newcombe (1998) method 10, same as review_stats.py
    n = a + b + c + d; p1 = (a + b) / n; p2 = (a + c) / n; l1, u1 = wilson(a + b, n); l2, u2 = wilson(a + c, n)
    den = math.sqrt((a + b) * (c + d) * (a + c) * (b + d)) or 1; phi = (a * d - b * c) / den; D = p1 - p2
    dl = math.sqrt((p1 - l1) ** 2 - 2 * phi * (p1 - l1) * (u2 - p2) + (u2 - p2) ** 2)
    du = math.sqrt((u1 - p1) ** 2 - 2 * phi * (u1 - p1) * (p2 - l2) + (p2 - l2) ** 2)
    return round(100 * D, 1), round(100 * (D - dl), 1), round(100 * (D + du), 1)

def sign_p(w, l):
    n = w + l; k = min(w, l)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n) if n else 1.0


R = _P.RUNS
PAIRS = {"heldout_pall": "heldout", "ext_pall": "ext", "pair3_pall": "pair3_sonnet", "pair4_pall": "pair4_sonnet"}
ARMS = ["B1", "B2", "P", "PALL"]
rows, missing = [], []
for xs, base in PAIRS.items():
    for d in sorted((R / base).iterdir()):
        bf = d / "result.json"
        if not bf.exists():
            continue
        b = json.loads(bf.read_text())
        if b.get("n_correct") != 1:
            continue
        pf = R / xs / d.name / "result.json"
        if not pf.exists() or "PALL" not in json.loads(pf.read_text())["arms"]:
            missing.append(f"{xs}/{d.name}"); continue
        recs = {a: b["arms"].get(a, {}) for a in ARMS[:3]}
        recs["PALL"] = json.loads(pf.read_text())["arms"]["PALL"]
        rows.append((base, d.name, b["labels"], recs))

out = {"n": len(rows), "missing": missing, "arms": {}, "paired": {}, "by_split": {}}
ok = {a: [] for a in ARMS}
for base, iid, lab, recs in rows:
    for a in ARMS:
        ok[a].append(bool(lab[select_tests(recs[a], True)[0]]))
n = len(rows)
for a in ARMS:
    k = sum(ok[a]); lo, hi = wilson(k, n)
    sep = withheld = written = gchk = gpass = empty = 0; toks = []
    for base, iid, lab, recs in rows:
        r = recs[a]
        sep += select_tests(r, True)[1]["disc"] > 0
        rv = r.get("review") or []
        written += len(rv); withheld += sum(x.get("decision") != "ADMIT" for x in rv); empty += not rv
        for fn, per in (r.get("gold") or {}).items():
            if fn in (r.get("admitted") or []):
                st = (per.get("gold") or [{}])[0].get("status")
                if st:
                    gchk += 1; gpass += st == "pass"
        toks.append((r.get("acct") or {}).get("tokens", 0))
    out["arms"][a] = {"k": k, "pct": round(100 * k / n, 1), "ci": [round(100 * lo, 1), round(100 * hi, 1)],
                      "issues_with_separating_test": sep, "issues_with_empty_review": empty, "tests_written": written, "tests_withheld": withheld,
                      "admitted_pass_on_dev_fix": [gpass, gchk, round(100 * gpass / gchk, 1) if gchk else None],
                      "median_tokens": int(statistics.median(toks)), "mean_tokens": int(statistics.mean(toks))}
for x, y in [("PALL", "P"), ("PALL", "B2"), ("PALL", "B1"), ("B2", "P")]:
    a = sum(p and q for p, q in zip(ok[x], ok[y])); b = sum(p and not q for p, q in zip(ok[x], ok[y]))
    c = sum(q and not p for p, q in zip(ok[x], ok[y])); d = n - a - b - c
    out["paired"][f"{x}-{y}"] = {"wins": b, "losses": c, "sign_p": round(sign_p(b, c), 4), "diff_ci_pct": newcombe(a, b, c, d)}
for base in PAIRS.values():
    idx = [i for i, r in enumerate(rows) if r[0] == base]
    out["by_split"][base] = {"n": len(idx), **{a: sum(ok[a][i] for i in idx) for a in ARMS}}
pathlib.Path("results/pall.json").write_text(json.dumps(out, indent=1))
print(json.dumps({k: v for k, v in out.items() if k != "missing"}, indent=1), "\nmissing:", len(missing))
