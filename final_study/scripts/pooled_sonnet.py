"""The largest clean Sonnet test set: every decisive issue that ran after the protocol was frozen.
Held-out (36, pre-registered) + extension (58) + two other pairs of systems (108 + 114) = 316 issues.
The 24-issue pilot is excluded because we used it to develop the pipeline.
Writes results/pooled_sonnet.json."""
import json, math, pathlib, sys
HERE = pathlib.Path(__file__).resolve().parents[1]


def wilson(k, n, z=1.96):
    p = k / n; d = 1 + z * z / n; c = p + z * z / (2 * n); r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - r) / d, (c + r) / d


def newcombe(a, b, c, d):  # paired proportions, Newcombe (1998) method 10, same as review_stats.py
    n = a + b + c + d; p1 = (a + b) / n; p2 = (a + c) / n; l1, u1 = wilson(a + b, n); l2, u2 = wilson(a + c, n)
    den = math.sqrt((a + b) * (c + d) * (a + c) * (b + d)) or 1; phi = (a * d - b * c) / den; D = p1 - p2
    dl = math.sqrt((p1 - l1) ** 2 - 2 * phi * (p1 - l1) * (u2 - p2) + (u2 - p2) ** 2)
    du = math.sqrt((u1 - p1) ** 2 - 2 * phi * (u1 - p1) * (p2 - l2) + (p2 - l2) ** 2)
    return round(100 * D, 1), round(100 * (D - dl), 1), round(100 * (D + du), 1)


SPLITS = ["heldout", "ext", "pair3_sonnet", "pair4_sonnet"]
ARMS = ["B0", "SIM", "B1", "B2", "P", "VOTE-B2", "VOTE-P", "B2-norev", "P-norev"]
o = json.load(open(HERE / "results" / "selection_results.json"))
rows = [r for r in o["rows"] if r["split"] in SPLITS and r["n_correct"] == 1]


def sign_p(w, l):
    n = w + l; k = min(w, l)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n) if n else 1.0


out = {"n": len(rows), "by_split": {s: sum(r["split"] == s for r in rows) for s in SPLITS}, "arms": {}, "paired": {}}
for a in ARMS:
    k = sum(bool(r["correct"][a]) for r in rows); lo, hi = wilson(k, len(rows))
    out["arms"][a] = {"k": k, "pct": round(100 * k / len(rows), 1), "ci": [round(100 * lo, 1), round(100 * hi, 1)]}
for x, y in [("B2", "P"), ("B2", "B1"), ("P", "B1"), ("B2", "B0"), ("B2", "SIM"), ("B2-norev", "B2"), ("VOTE-B2", "B2")]:
    a = sum(r["correct"][x] and r["correct"][y] for r in rows); b = sum(r["correct"][x] and not r["correct"][y] for r in rows)
    c = sum(r["correct"][y] and not r["correct"][x] for r in rows); d = len(rows) - a - b - c
    out["paired"][f"{x}-{y}"] = {"wins": b, "losses": c, "sign_p": round(sign_p(b, c), 4), "diff_ci_pct": newcombe(a, b, c, d)}
(HERE / "results" / "pooled_sonnet.json").write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
