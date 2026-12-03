"""A0: How often is exactly one candidate correct in real multi-system pairs?

Uses official SWE-bench Verified resolved lists (SWE-bench/experiments) only.
No model calls. Outputs final_study/results/a0_headroom.json.
"""
import json, itertools, pathlib, statistics, sys
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P

EXP = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else _P.EXPERIMENTS)
OUT = pathlib.Path(__file__).resolve().parents[1] / "results" / "a0_headroom.json"
VERIFIED = [json.loads(l)["instance_id"] for l in
            open(pathlib.Path(__file__).resolve().parents[1] / "data" / "swebench_verified.jsonl")]
N = len(VERIFIED)

# Representative system per family named in the feedback (contemporary, Claude-3.5/3.7-era).
FAMILIES = {
    "SWE-agent": "20250225_sweagent_claude-3-7-sonnet",
    "Agentless": "20241202_agentless-1.5_claude-3.5-sonnet-20241022",
    "OpenHands": "20241029_OpenHands-CodeAct-2.1-sonnet-20241022",
    "AutoCodeRover": "20250122_autocoderover-v2.1-claude-3-5-sonnet-20241022",
    "Moatless": "20250611_moatless_claude-4-sonnet-20250514",
}


def resolved(sysdir):
    r = json.load(open(EXP / sysdir / "results" / "results.json"))
    return set(r.get("resolved", []))


def strat(a, b):
    c = {0: 0, 1: 0, 2: 0}
    for i in VERIFIED:
        c[(i in a) + (i in b)] += 1
    return c


fam = {k: resolved(v) for k, v in FAMILIES.items()}
pairs = []
for (ka, a), (kb, b) in itertools.combinations(fam.items(), 2):
    s = strat(a, b)
    pairs.append({"pair": f"{ka} vs {kb}", "rate_a": len(a) / N, "rate_b": len(b) / N,
                  "n0": s[0], "n1": s[1], "n2": s[2], "frac_exactly_one": s[1] / N})

# All systems: distribution of exactly-one fraction over every pair of systems
alls = {}
for d in sorted(EXP.iterdir()):
    f = d / "results" / "results.json"
    if f.exists():
        alls[d.name] = resolved(d.name)
allfr = [strat(a, b)[1] / N for a, b in itertools.combinations(alls.values(), 2)]
# Strong systems only (>=40% resolved): the realistic regime for selection
strong = {k: v for k, v in alls.items() if len(v) / N >= 0.40}
strongfr = [strat(a, b)[1] / N for a, b in itertools.combinations(strong.values(), 2)]

# Per-issue: across the 5 family systems, how many issues have a mixed pool?
k_correct = [sum(i in s for s in fam.values()) for i in VERIFIED]
pool = {k: k_correct.count(k) for k in range(len(fam) + 1)}

out = {
    "n_issues": N,
    "families": FAMILIES,
    "family_pairs": pairs,
    "family_pairs_mean_exactly_one": statistics.mean(p["frac_exactly_one"] for p in pairs),
    "all_systems": {"n_systems": len(alls), "n_pairs": len(allfr),
                    "median_exactly_one": statistics.median(allfr),
                    "p10": sorted(allfr)[len(allfr) // 10], "p90": sorted(allfr)[9 * len(allfr) // 10]},
    "strong_systems": {"n_systems": len(strong), "n_pairs": len(strongfr),
                       "median_exactly_one": statistics.median(strongfr) if strongfr else None},
    "five_family_pool_k_correct": pool,
}
OUT.parent.mkdir(parents=True, exist_ok=True)
json.dump(out, open(OUT, "w"), indent=2)
print(json.dumps(out, indent=2))
